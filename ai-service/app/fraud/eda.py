from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import statistics
import subprocess
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

UCI_DATASET_ID = 562
UCI_DATASET_NAME = "Shill Bidding Dataset"
UCI_SOURCE_URL = "https://archive.ics.uci.edu/dataset/562/shill+bidding+dataset"
UCI_ARCHIVE_URL = "https://archive.ics.uci.edu/static/public/562/shill+bidding+dataset.zip"
UCI_LICENSE = "CC BY 4.0"

UCI_ID_COLUMNS: tuple[str, ...] = ("Record_ID", "Auction_ID", "Bidder_ID")
UCI_FEATURE_COLUMNS: tuple[str, ...] = (
    "Bidder_Tendency",
    "Bidding_Ratio",
    "Successive_Outbidding",
    "Last_Bidding",
    "Auction_Bids",
    "Starting_Price_Average",
    "Early_Bidding",
    "Winning_Ratio",
    "Auction_Duration",
)
UCI_LABEL_COLUMN = "Class"
EXPECTED_UCI_COLUMNS: tuple[str, ...] = (
    *UCI_ID_COLUMNS,
    *UCI_FEATURE_COLUMNS,
    UCI_LABEL_COLUMN,
)

EDA_CSV_FIELDNAMES: tuple[str, ...] = (
    "section",
    "name",
    "role",
    "dtype",
    "count",
    "missing_count",
    "missing_rate",
    "distinct_count",
    "min",
    "p25",
    "median",
    "mean",
    "std",
    "p75",
    "max",
    "notes",
)

UNIT_PARITY_NOTES: dict[str, str] = {
    "Bidder_Tendency": "Normalized ratio [0,1]; runtime maps to bidder_tendency.",
    "Bidding_Ratio": "Normalized ratio [0,1]; runtime maps to bidding_ratio.",
    "Successive_Outbidding": (
        "UCI discrete {0, 0.5, 1}; runtime v1 sets successive_outbidding=null "
        "because Auction rejects consecutive bids by the current leader."
    ),
    "Last_Bidding": "Normalized auction progress [0,1]; runtime maps to last_bidding.",
    "Auction_Bids": (
        "UCI stores normalized auction bid tendency; runtime computes prefix bid count "
        "divided by mean historical same-category peer bids at the same elapsed ratio."
    ),
    "Starting_Price_Average": (
        "Scale mismatch: UCI stores normalized [0,1] value while runtime "
        "auction_starting_price uses positive integer VND."
    ),
    "Early_Bidding": (
        "UCI stores normalized early progress [0,1]; runtime early_bidding is binary "
        "1 if first bid < 25% of duration else 0."
    ),
    "Winning_Ratio": "Normalized ratio [0,1]; runtime maps to winning_ratio.",
    "Auction_Duration": (
        "Unit mismatch: UCI stores duration in days while runtime auction_duration uses seconds."
    ),
}

_MISSING_TOKENS = frozenset({"", "na", "n/a", "null", "none", "nan"})


def compute_sha256(file_path: Path) -> str:
    digest = hashlib.sha256()
    with file_path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _detect_git_commit() -> str | None:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = result.stdout.strip()
    return value or None


def _is_missing(raw: str | None) -> bool:
    if raw is None:
        return True
    return raw.strip().lower() in _MISSING_TOKENS


def _percentile(sorted_values: Sequence[float], q: float) -> float:
    if not sorted_values:
        raise ValueError("Cannot compute percentile of an empty sequence")
    if len(sorted_values) == 1:
        return sorted_values[0]
    position = (len(sorted_values) - 1) * q
    lower_index = math.floor(position)
    upper_index = math.ceil(position)
    if lower_index == upper_index:
        return sorted_values[lower_index]
    weight = position - lower_index
    return sorted_values[lower_index] * (1.0 - weight) + sorted_values[upper_index] * weight


def _fmt_float(value: float | None) -> str:
    if value is None:
        return ""
    return f"{value:.6f}"


def _empty_eda_row(
    *,
    section: str,
    name: str,
    role: str,
    dtype: str,
    count: int = 0,
    missing_count: int = 0,
    missing_rate: float | None = None,
    distinct_count: int | None = None,
    min_val: float | None = None,
    p25: float | None = None,
    median: float | None = None,
    mean: float | None = None,
    std: float | None = None,
    p75: float | None = None,
    max_val: float | None = None,
    notes: str = "",
) -> dict[str, str]:
    return {
        "section": section,
        "name": name,
        "role": role,
        "dtype": dtype,
        "count": str(count),
        "missing_count": str(missing_count),
        "missing_rate": _fmt_float(missing_rate),
        "distinct_count": "" if distinct_count is None else str(distinct_count),
        "min": _fmt_float(min_val),
        "p25": _fmt_float(p25),
        "median": _fmt_float(median),
        "mean": _fmt_float(mean),
        "std": _fmt_float(std),
        "p75": _fmt_float(p75),
        "max": _fmt_float(max_val),
        "notes": notes,
    }


def _relative_display_path(path: Path) -> str:
    resolved = path.resolve()
    try:
        repo_root = Path(__file__).resolve().parents[3]
        return resolved.relative_to(repo_root).as_posix()
    except ValueError:
        return path.as_posix()


def analyze_uci_csv(
    csv_path: Path,
    *,
    source_url: str = UCI_SOURCE_URL,
    git_commit: str | None = None,
) -> tuple[list[dict[str, str]], dict[str, object]]:
    if not csv_path.is_file():
        raise FileNotFoundError(f"UCI CSV file not found: {csv_path}")

    sha256 = compute_sha256(csv_path)
    size_bytes = csv_path.stat().st_size

    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            raise ValueError("UCI CSV file has no header row")
        columns = tuple(col.strip() for col in reader.fieldnames)
        missing_cols = [col for col in EXPECTED_UCI_COLUMNS if col not in columns]
        unexpected_cols = [col for col in columns if col not in EXPECTED_UCI_COLUMNS]
        if missing_cols or unexpected_cols:
            details: list[str] = []
            if missing_cols:
                details.append(f"missing columns: {', '.join(missing_cols)}")
            if unexpected_cols:
                details.append(f"unexpected columns: {', '.join(unexpected_cols)}")
            raise ValueError(f"Invalid UCI CSV schema ({'; '.join(details)})")

        rows = list(reader)

    if not rows:
        raise ValueError("UCI CSV file contains zero data rows")

    row_count = len(rows)
    missing_counts: dict[str, int] = dict.fromkeys(EXPECTED_UCI_COLUMNS, 0)
    distinct_values: dict[str, set[str]] = {col: set() for col in EXPECTED_UCI_COLUMNS}
    numeric_values: dict[str, list[float]] = {col: [] for col in UCI_FEATURE_COLUMNS}
    zero_counts: dict[str, int] = dict.fromkeys(UCI_FEATURE_COLUMNS, 0)
    non_numeric_counts: dict[str, int] = dict.fromkeys(UCI_FEATURE_COLUMNS, 0)

    record_id_counter: Counter[str] = Counter()
    pair_counter: Counter[tuple[str, str]] = Counter()
    auction_row_counts: Counter[str] = Counter()
    auction_has_shill: dict[str, bool] = {}
    bidder_auctions: dict[str, set[str]] = defaultdict(set)
    class_counter: Counter[int] = Counter()

    for line_index, row in enumerate(rows, start=2):
        for col in EXPECTED_UCI_COLUMNS:
            raw_val = row.get(col)
            if _is_missing(raw_val):
                missing_counts[col] += 1
            else:
                cleaned = raw_val.strip() if raw_val is not None else ""
                distinct_values[col].add(cleaned)

        raw_record_id = (row.get("Record_ID") or "").strip()
        raw_auction_id = (row.get("Auction_ID") or "").strip()
        raw_bidder_id = (row.get("Bidder_ID") or "").strip()

        if not _is_missing(raw_record_id):
            record_id_counter[raw_record_id] += 1
        if not _is_missing(raw_auction_id):
            auction_row_counts[raw_auction_id] += 1
            auction_has_shill.setdefault(raw_auction_id, False)
        if not _is_missing(raw_auction_id) and not _is_missing(raw_bidder_id):
            pair_counter[(raw_auction_id, raw_bidder_id)] += 1
            bidder_auctions[raw_bidder_id].add(raw_auction_id)

        raw_label = row.get(UCI_LABEL_COLUMN)
        if not _is_missing(raw_label):
            label_str = (raw_label or "").strip()
            if label_str not in {"0", "1"}:
                raise ValueError(
                    f"Invalid binary label {label_str!r} in column '{UCI_LABEL_COLUMN}' "
                    f"at line {line_index}"
                )
            label_int = int(label_str)
            class_counter[label_int] += 1
            if label_int == 1 and not _is_missing(raw_auction_id):
                auction_has_shill[raw_auction_id] = True

        for col in UCI_FEATURE_COLUMNS:
            raw_feat = row.get(col)
            if _is_missing(raw_feat):
                continue
            assert raw_feat is not None
            try:
                parsed = float(raw_feat.strip())
            except ValueError:
                missing_counts[col] += 1
                non_numeric_counts[col] += 1
                continue
            if not math.isfinite(parsed):
                missing_counts[col] += 1
                non_numeric_counts[col] += 1
                continue
            numeric_values[col].append(parsed)
            if parsed == 0.0:
                zero_counts[col] += 1

    duplicate_record_ids = sum(count - 1 for count in record_id_counter.values() if count > 1)
    duplicate_pairs = sum(count - 1 for count in pair_counter.values() if count > 1)

    class_0_count = class_counter[0]
    class_1_count = class_counter[1]
    labeled_count = class_0_count + class_1_count
    positive_rate = (class_1_count / labeled_count) if labeled_count > 0 else 0.0
    imbalance_ratio = (class_0_count / class_1_count) if class_1_count > 0 else None

    unique_auctions = len(auction_row_counts)
    unique_bidders = len(bidder_auctions)
    auction_sizes = sorted(float(c) for c in auction_row_counts.values())
    auctions_with_shill = sum(1 for has_shill in auction_has_shill.values() if has_shill)
    auctions_without_shill = unique_auctions - auctions_with_shill
    shill_auction_rate = (auctions_with_shill / unique_auctions) if unique_auctions > 0 else 0.0
    bidders_multi_auction = sum(1 for auc_set in bidder_auctions.values() if len(auc_set) > 1)
    group_kfold_5_feasible = unique_auctions >= 5 and auctions_with_shill >= 5

    eda_rows: list[dict[str, str]] = [
        _empty_eda_row(
            section="dataset_summary",
            name="total_rows",
            role="dataset",
            dtype="int",
            count=row_count,
            notes=f"source={source_url}",
        ),
        _empty_eda_row(
            section="dataset_summary",
            name="total_columns",
            role="dataset",
            dtype="int",
            count=len(columns),
            notes="3 IDs + 9 features + 1 binary Class label",
        ),
        _empty_eda_row(
            section="dataset_summary",
            name="duplicate_record_ids",
            role="integrity",
            dtype="int",
            count=duplicate_record_ids,
            notes="Extra rows sharing an existing Record_ID",
        ),
        _empty_eda_row(
            section="dataset_summary",
            name="duplicate_auction_bidder_pairs",
            role="integrity",
            dtype="int",
            count=duplicate_pairs,
            notes="Extra rows sharing an existing (Auction_ID, Bidder_ID) pair",
        ),
        _empty_eda_row(
            section="class_distribution",
            name="Class=0",
            role="label",
            dtype="int",
            count=class_0_count,
            notes="Normal (non-shill) bidder-auction rows",
        ),
        _empty_eda_row(
            section="class_distribution",
            name="Class=1",
            role="label",
            dtype="int",
            count=class_1_count,
            notes="Shill bidder-auction rows",
        ),
        _empty_eda_row(
            section="class_distribution",
            name="positive_rate",
            role="label",
            dtype="float",
            count=labeled_count,
            mean=positive_rate,
            notes=(
                f"imbalance_ratio={imbalance_ratio:.4f}"
                if imbalance_ratio is not None
                else "no positive samples"
            ),
        ),
        _empty_eda_row(
            section="group_summary",
            name="Auction_ID",
            role="group_key",
            dtype="string",
            count=unique_auctions,
            min_val=min(auction_sizes) if auction_sizes else None,
            p25=_percentile(auction_sizes, 0.25) if auction_sizes else None,
            median=_percentile(auction_sizes, 0.5) if auction_sizes else None,
            mean=statistics.fmean(auction_sizes) if auction_sizes else None,
            std=statistics.stdev(auction_sizes) if len(auction_sizes) > 1 else 0.0,
            p75=_percentile(auction_sizes, 0.75) if auction_sizes else None,
            max_val=max(auction_sizes) if auction_sizes else None,
            notes=(
                f"auctions_with_shill={auctions_with_shill}; "
                f"shill_auction_rate={shill_auction_rate:.4f}; "
                f"group_kfold_5_feasible={group_kfold_5_feasible}"
            ),
        ),
        _empty_eda_row(
            section="group_summary",
            name="Bidder_ID",
            role="identifier",
            dtype="string",
            count=unique_bidders,
            notes=f"bidders_across_multiple_auctions={bidders_multi_auction}",
        ),
    ]

    for col in UCI_ID_COLUMNS:
        miss = missing_counts[col]
        eda_rows.append(
            _empty_eda_row(
                section="column_profile",
                name=col,
                role="id_excluded_from_X",
                dtype="string",
                count=row_count - miss,
                missing_count=miss,
                missing_rate=miss / row_count,
                distinct_count=len(distinct_values[col]),
                notes=(
                    "GroupKFold group key; excluded from model feature matrix X."
                    if col == "Auction_ID"
                    else "Identifier only; excluded from model feature matrix X."
                ),
            )
        )

    for col in UCI_FEATURE_COLUMNS:
        vals = sorted(numeric_values[col])
        miss = missing_counts[col]
        non_num = non_numeric_counts[col]
        note_parts = [f"zero_count={zero_counts[col]}"]
        if non_num > 0:
            note_parts.append(f"non_numeric_or_non_finite={non_num}")
        note_parts.append(UNIT_PARITY_NOTES[col])
        eda_rows.append(
            _empty_eda_row(
                section="column_profile",
                name=col,
                role="feature",
                dtype="float",
                count=len(vals),
                missing_count=miss,
                missing_rate=miss / row_count,
                distinct_count=len(distinct_values[col]),
                min_val=vals[0] if vals else None,
                p25=_percentile(vals, 0.25) if vals else None,
                median=_percentile(vals, 0.5) if vals else None,
                mean=statistics.fmean(vals) if vals else None,
                std=statistics.stdev(vals) if len(vals) > 1 else (0.0 if vals else None),
                p75=_percentile(vals, 0.75) if vals else None,
                max_val=vals[-1] if vals else None,
                notes="; ".join(note_parts),
            )
        )

    label_miss = missing_counts[UCI_LABEL_COLUMN]
    eda_rows.append(
        _empty_eda_row(
            section="column_profile",
            name=UCI_LABEL_COLUMN,
            role="label",
            dtype="binary_int",
            count=labeled_count,
            missing_count=label_miss,
            missing_rate=label_miss / row_count,
            distinct_count=len(distinct_values[UCI_LABEL_COLUMN]),
            min_val=0.0 if class_0_count > 0 else (1.0 if class_1_count > 0 else None),
            mean=positive_rate if labeled_count > 0 else None,
            max_val=1.0 if class_1_count > 0 else (0.0 if class_0_count > 0 else None),
            notes="Binary target: 0=normal, 1=shill",
        )
    )

    manifest: dict[str, object] = {
        "dataset_name": UCI_DATASET_NAME,
        "uci_dataset_id": UCI_DATASET_ID,
        "source_url": source_url,
        "archive_url": UCI_ARCHIVE_URL,
        "license": UCI_LICENSE,
        "file_path": _relative_display_path(csv_path),
        "sha256": sha256,
        "size_bytes": size_bytes,
        "row_count": row_count,
        "column_count": len(columns),
        "columns": list(columns),
        "id_columns": list(UCI_ID_COLUMNS),
        "feature_columns": list(UCI_FEATURE_COLUMNS),
        "label_column": UCI_LABEL_COLUMN,
        "group_key": "Auction_ID",
        "class_distribution": {
            "class_0": class_0_count,
            "class_1": class_1_count,
            "positive_rate": round(positive_rate, 6),
            "imbalance_ratio": round(imbalance_ratio, 6) if imbalance_ratio is not None else None,
        },
        "auction_group_summary": {
            "unique_auctions": unique_auctions,
            "unique_bidders": unique_bidders,
            "rows_per_auction_min": int(min(auction_sizes)) if auction_sizes else 0,
            "rows_per_auction_median": round(_percentile(auction_sizes, 0.5), 4)
            if auction_sizes
            else 0.0,
            "rows_per_auction_mean": round(statistics.fmean(auction_sizes), 4)
            if auction_sizes
            else 0.0,
            "rows_per_auction_max": int(max(auction_sizes)) if auction_sizes else 0,
            "auctions_with_shill": auctions_with_shill,
            "auctions_without_shill": auctions_without_shill,
            "shill_auction_rate": round(shill_auction_rate, 6),
            "bidders_across_multiple_auctions": bidders_multi_auction,
            "group_kfold_5_feasible": group_kfold_5_feasible,
        },
        "duplicate_summary": {
            "duplicate_record_ids": duplicate_record_ids,
            "duplicate_auction_bidder_pairs": duplicate_pairs,
        },
        "missing_summary": {col: missing_counts[col] for col in EXPECTED_UCI_COLUMNS},
        "runtime_parity_notes": dict(UNIT_PARITY_NOTES),
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "git_commit": git_commit if git_commit is not None else _detect_git_commit(),
    }

    return eda_rows, manifest


def write_eda_outputs(
    csv_path: Path,
    eda_output_path: Path,
    manifest_output_path: Path,
    *,
    source_url: str = UCI_SOURCE_URL,
    git_commit: str | None = None,
) -> tuple[list[dict[str, str]], dict[str, object]]:
    eda_rows, manifest = analyze_uci_csv(csv_path, source_url=source_url, git_commit=git_commit)

    eda_output_path.parent.mkdir(parents=True, exist_ok=True)
    with eda_output_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=EDA_CSV_FIELDNAMES, lineterminator="\n")
        writer.writeheader()
        writer.writerows(eda_rows)

    manifest_output_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_output_path.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return eda_rows, manifest


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate and run EDA on the UCI Shill Bidding CSV dataset."
    )
    parser.add_argument(
        "--input",
        type=Path,
        required=True,
        help="Path to data/uci_shill_bidding.csv",
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Path to write results/uci_eda.csv",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        required=True,
        help="Path to write data/uci_shill_bidding.manifest.json",
    )
    args = parser.parse_args(argv)
    _, manifest = write_eda_outputs(args.input, args.output, args.manifest)
    print(
        f"EDA complete: rows={manifest['row_count']} cols={manifest['column_count']} "
        f"sha256={manifest['sha256']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
