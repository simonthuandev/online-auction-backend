from app.fraud.features import FEATURE_NAMES

RULE_REASON_BY_FEATURE: dict[str, str] = {
    "bidder_tendency": "high_seller_concentration",
    "bidding_ratio": "high_bidding_ratio",
    "winning_ratio": "low_winning_ratio",
}

SHAP_REASON_BY_FEATURE: dict[str, str] = {
    "bidder_tendency": "high_seller_concentration",
    "bidding_ratio": "high_bidding_ratio",
    "successive_outbidding": "successive_outbidding",
    "last_bidding": "late_bidding",
    "auction_bids": "high_auction_bid_volume",
    "auction_starting_price": "unusual_starting_price",
    "early_bidding": "early_bidding",
    "winning_ratio": "low_winning_ratio",
    "auction_duration": "unusual_auction_duration",
}

for feature_name in FEATURE_NAMES:
    if feature_name not in SHAP_REASON_BY_FEATURE:
        raise RuntimeError(f"Missing fraud reason mapping for {feature_name}")
