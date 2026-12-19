from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from app.fraud.eda import (
    EDA_CSV_FIELDNAMES,
    EXPECTED_UCI_COLUMNS,
    analyze_uci_csv,
    compute_sha256,
    write_eda_outputs,
)


def _write_csv(path: Path, fieldnames: list[str], rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(fieldnames)
        writer.writerows(rows)


def _sample_rows() -> list[list[str]]:
    return [
        ["1", "100", "b1", "0.2", "0.4", "0", "0.1", "0.0", "0.9", "0.05", "0.5", "5", "0"],
        ["2", "100", "b2", "0.8", "0.6", "1", "0.9", "0.5", "0.9", "0.10", "0.0", "5", "1"],
        ["3", "101", "b1", "0.3", "0.5", "0.5", "0.2", "0.25", "0.0", "0.15", "1.0", "7", "0"],
        ["3", "101", "b1", "0.1", "0.2", "0", "0.4", "0.25", "0.0", "0.20", "0.2", "7", "0"],
    ]


def test_analyze_uci_csv_computes_counts_groups_and_duplicates(tmp_path: Path) -> None:
    csv_path = tmp_path / "sample.csv"
    eda_path = tmp_path / "results" / "uci_eda.csv"
    manifest_path = tmp_path / "data" / "manifest.json"
    _write_csv(csv_path, list(EXPECTED_UCI_COLUMNS), _sample_rows())

    eda_rows, manifest = write_eda_outputs(
        csv_path,
        eda_path,
        manifest_path,
        git_commit="test-commit",
    )

    assert manifest["row_count"] == 4
    assert manifest["column_count"] == 13
    assert manifest["sha256"] == compute_sha256(csv_path)
    assert manifest["git_commit"] == "test-commit"

    class_dist = manifest["class_distribution"]
    assert isinstance(class_dist, dict)
    assert class_dist["class_0"] == 3
    assert class_dist["class_1"] == 1
    assert class_dist["positive_rate"] == pytest.approx(0.25)
    assert class_dist["imbalance_ratio"] == pytest.approx(3.0)

    group_summary = manifest["auction_group_summary"]
    assert isinstance(group_summary, dict)
    assert group_summary["unique_auctions"] == 2
    assert group_summary["unique_bidders"] == 2
    assert group_summary["auctions_with_shill"] == 1
    assert group_summary["auctions_without_shill"] == 1
    assert group_summary["bidders_across_multiple_auctions"] == 1
    assert group_summary["group_kfold_5_feasible"] is False

    dup_summary = manifest["duplicate_summary"]
    assert isinstance(dup_summary, dict)
    assert dup_summary["duplicate_record_ids"] == 1
    assert dup_summary["duplicate_auction_bidder_pairs"] == 1

    assert eda_path.is_file()
    assert manifest_path.is_file()
    with eda_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        assert tuple(reader.fieldnames or ()) == EDA_CSV_FIELDNAMES
        written_rows = list(reader)
    assert len(written_rows) == len(eda_rows)
    by_section_name = {(row["section"], row["name"]): row for row in written_rows}
    assert by_section_name[("column_profile", "Bidder_Tendency")]["min"] == "0.100000"
    assert by_section_name[("column_profile", "Bidder_Tendency")]["max"] == "0.800000"
    assert by_section_name[("column_profile", "Auction_Duration")]["median"] == "6.000000"


def test_analyze_uci_csv_rejects_missing_column(tmp_path: Path) -> None:
    csv_path = tmp_path / "missing_col.csv"
    columns = [col for col in EXPECTED_UCI_COLUMNS if col != "Auction_Duration"]
    row = ["1", "100", "b1", "0.2", "0.4", "0", "0.1", "0", "0", "0", "0", "0"]
    _write_csv(csv_path, columns, [row])

    with pytest.raises(ValueError, match="missing columns: Auction_Duration"):
        analyze_uci_csv(csv_path)


def test_analyze_uci_csv_rejects_non_binary_label(tmp_path: Path) -> None:
    csv_path = tmp_path / "bad_label.csv"
    row = ["1", "100", "b1", "0.2", "0.4", "0", "0.1", "0", "0", "0", "0", "5", "2"]
    _write_csv(csv_path, list(EXPECTED_UCI_COLUMNS), [row])

    with pytest.raises(ValueError, match="Invalid binary label '2'"):
        analyze_uci_csv(csv_path)


def test_analyze_uci_csv_counts_missing_and_non_finite_values(tmp_path: Path) -> None:
    csv_path = tmp_path / "missing_vals.csv"
    rows = [
        ["1", "100", "b1", "", "0.4", "0", "NaN", "0.1", "0.2", "0.05", "0.5", "5", "0"],
        ["2", "100", "b2", "0.5", "0.6", "0", "inf", "0.2", "0.2", "0.10", "0.2", "5", "1"],
    ]
    _write_csv(csv_path, list(EXPECTED_UCI_COLUMNS), rows)

    _, manifest = analyze_uci_csv(csv_path)
    missing = manifest["missing_summary"]
    assert isinstance(missing, dict)
    assert missing["Bidder_Tendency"] == 1
    assert missing["Last_Bidding"] == 2
    assert missing["Bidding_Ratio"] == 0


def test_real_uci_dataset_matches_manifest() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    csv_path = repo_root / "data" / "uci_shill_bidding.csv"
    manifest_path = repo_root / "data" / "uci_shill_bidding.manifest.json"
    if not csv_path.is_file() or not manifest_path.is_file():
        pytest.skip("Real UCI dataset or manifest not present in this checkout")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["sha256"] == compute_sha256(csv_path)
    assert manifest["row_count"] == 6321
    assert manifest["column_count"] == 13
    assert tuple(manifest["columns"]) == EXPECTED_UCI_COLUMNS
    assert manifest["auction_group_summary"]["group_kfold_5_feasible"] is True
