import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from uuid import UUID

import pytest

from app.simulate.recommendation import SimulationConfig, generate_dataset


def read_rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def test_same_seed_and_config_reproduce_all_files(tmp_path: Path) -> None:
    first, second, different = (tmp_path / name for name in ("first", "second", "different"))
    config = SimulationConfig(seed=91, days=10, users=20)
    generate_dataset(config, first)
    generate_dataset(config, second)
    generate_dataset(SimulationConfig(seed=92, days=10, users=20), different)

    names = {path.name for path in first.iterdir()}
    assert names == {
        "auctions.csv",
        "interactions_train.csv",
        "interactions_validation.csv",
        "interactions_test.csv",
        "manifest.json",
    }
    assert all((first / name).read_bytes() == (second / name).read_bytes() for name in names)
    assert (first / "interactions_train.csv").read_bytes() != (
        different / "interactions_train.csv"
    ).read_bytes()
    with pytest.raises(ValueError, match="directory must be empty"):
        generate_dataset(config, first)


@pytest.fixture
def dataset_dir(tmp_path: Path) -> Path:
    generate_dataset(SimulationConfig(), tmp_path)
    return tmp_path


def test_split_boundaries_and_cold_start_users(dataset_dir: Path) -> None:
    manifest = json.loads((dataset_dir / "manifest.json").read_text(encoding="utf-8"))
    names = ("train", "validation", "test")
    timeline = []
    for name in names:
        rows = read_rows(dataset_dir / f"interactions_{name}.csv")
        assert len(rows) == manifest["interactionCounts"][name] > 0
        timeline.append(rows)
    train, validation, test = timeline
    for rows, name in zip(timeline, names, strict=True):
        times = [row["occurredAt"] for row in rows]
        assert times == sorted(times)
        assert times[0] >= manifest["splitStartsAt"][name]
        assert all(time.endswith("Z") for time in times)
    assert train[-1]["occurredAt"] < manifest["splitStartsAt"]["validation"]
    assert validation[-1]["occurredAt"] < manifest["splitStartsAt"]["test"]
    cold_users = set(manifest["coldStartUserIds"])
    warm_users = set(manifest["warmStartUserIds"])
    train_users = {row["userId"] for row in train}
    val_users = {row["userId"] for row in validation}
    test_users = {row["userId"] for row in test}
    assert cold_users
    assert warm_users
    assert cold_users.isdisjoint(warm_users)
    assert not (cold_users & (train_users | val_users))
    assert cold_users <= test_users
    assert warm_users <= train_users
    assert warm_users | cold_users == test_users


def test_auction_events_follow_lifecycle_and_ownership(dataset_dir: Path) -> None:
    auctions = {row["auctionId"]: row for row in read_rows(dataset_dir / "auctions.csv")}
    events = [
        row
        for name in ("train", "validation", "test")
        for row in read_rows(dataset_dir / f"interactions_{name}.csv")
    ]
    assert {row["type"] for row in events} == {"view", "watch", "bid", "won"}
    assert len({row["eventId"] for row in events}) == len(events)
    assert len({(row["auctionId"], row["userId"], row["type"]) for row in events}) == len(events)

    bids: dict[str, list[tuple[str, str]]] = defaultdict(list)
    wins: dict[str, str] = {}
    views: dict[tuple[str, str], str] = {}
    watch_counts: Counter[tuple[str, str]] = Counter()
    for row in events:
        UUID(row["eventId"])
        UUID(row["userId"])
        auction = auctions[row["auctionId"]]
        assert row["userId"] != auction["sellerId"]
        time = row["occurredAt"]
        pair = (row["userId"], row["auctionId"])
        match row["type"]:
            case "view":
                assert auction["publishedAt"] <= time < auction["endTime"]
                views[pair] = time
            case "watch":
                assert auction["publishedAt"] <= time < auction["endTime"]
                watch_counts[pair] += 1
            case "bid":
                assert auction["startTime"] <= time < auction["endTime"]
                assert pair in views and views[pair] < time
                bids[row["auctionId"]].append((time, row["userId"]))
            case "won":
                assert time > auction["endTime"]
                assert row["auctionId"] not in wins
                wins[row["auctionId"]] = row["userId"]

    assert all(count <= 1 for count in watch_counts.values())
    assert wins == {auction_id: max(entries)[1] for auction_id, entries in bids.items()}


def test_views_show_preference_changes_and_noise(dataset_dir: Path) -> None:
    manifest = json.loads((dataset_dir / "manifest.json").read_text(encoding="utf-8"))
    changes = {change["userId"]: change for change in manifest["personaChanges"]}
    categories = {
        auction["auctionId"]: auction["category"]
        for auction in read_rows(dataset_dir / "auctions.csv")
    }
    assert len(set(categories.values())) >= 3
    counts: Counter[tuple[str, str]] = Counter()
    for name in ("train", "validation", "test"):
        for event in read_rows(dataset_dir / f"interactions_{name}.csv"):
            change = changes.get(event["userId"])
            if change is None or event["type"] != "view":
                continue
            before = event["occurredAt"] < change["occurredAt"]
            phase = "before" if before else "after"
            target = change["fromCategory"] if before else change["toCategory"]
            kind = "preferred" if categories[event["auctionId"]] == target else "noise"
            counts[phase, kind] += 1

    for phase in ("before", "after"):
        assert counts[phase, "preferred"] > counts[phase, "noise"] > 0


def test_noise_rate_controls_off_category_views_and_validates_bounds(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="noise_rate"):
        SimulationConfig(noise_rate=-0.1)
    with pytest.raises(ValueError, match="noise_rate"):
        SimulationConfig(noise_rate=1.1)

    rates = {}
    for label, noise_rate in (("zero", 0.0), ("high", 0.7)):
        out = tmp_path / label
        generate_dataset(
            SimulationConfig(
                seed=42, days=10, users=20, auctions_per_day=12, noise_rate=noise_rate
            ),
            out,
        )
        manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["noiseRate"] == noise_rate
        changes = {c["userId"]: c for c in manifest["personaChanges"]}
        categories = {a["auctionId"]: a["category"] for a in read_rows(out / "auctions.csv")}
        # Reconstruct initial personas for non-switching users from first day is not needed:
        # check switching users before their switch day against fromCategory.
        off_cat = 0
        total = 0
        for split in ("train", "validation", "test"):
            for ev in read_rows(out / f"interactions_{split}.csv"):
                change = changes.get(ev["userId"])
                if change is None or ev["type"] != "view":
                    continue
                if ev["occurredAt"] < change["occurredAt"]:
                    total += 1
                    if categories[ev["auctionId"]] != change["fromCategory"]:
                        off_cat += 1
        assert total > 0
        rates[label] = off_cat / total

    assert rates["zero"] == 0.0
    assert rates["high"] > 0.4
