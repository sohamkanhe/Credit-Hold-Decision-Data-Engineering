from pathlib import Path
from datetime import datetime
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import seaborn as sns

sns.set_theme(style="whitegrid", context="notebook")
plt.rcParams["figure.dpi"] = 140
pd.set_option("display.max_columns", 20)
pd.set_option("display.width", 160)

REQUIRED_FILES = [
    "ar_invoices.csv",
    "cash_receipts.csv",
    "company_codes.csv",
    "customer_master.csv",
    "fx_rates.csv",
]

# ==============================================================================
# 1. CLEANING
# ==============================================================================

def resolve_input_dir() -> Path:
    """Locate the directory containing the 5 raw CSV files."""
    script_root = Path(__file__).resolve().parents[2]
    candidates = [
        Path("."),
        Path("input_data"),
        Path("../input_data"),
        Path("../../input_data"),
        script_root / "input_data",
        Path("/content"),
    ]
    for folder in candidates:
        if all((folder / f).exists() for f in REQUIRED_FILES):
            return folder.resolve()
    raise FileNotFoundError(
        f"Missing one or more required CSV files: {REQUIRED_FILES}. "
        "Run this script from the folder containing the CSVs or ./input_data/."
    )


def load_raw_files(data_dir: Path) -> dict[str, pd.DataFrame]:
    """Load all raw CSV files strictly as strings to prevent silent coercion."""
    return {
        "invoices": pd.read_csv(data_dir / "ar_invoices.csv", dtype=str, keep_default_na=False),
        "receipts": pd.read_csv(data_dir / "cash_receipts.csv", dtype=str, keep_default_na=False),
        "companies": pd.read_csv(data_dir / "company_codes.csv", dtype=str, keep_default_na=False),
        "customers": pd.read_csv(data_dir / "customer_master.csv", dtype=str, keep_default_na=False),
        "fx": pd.read_csv(data_dir / "fx_rates.csv", dtype=str, keep_default_na=False),
    }


def clean_numeric_series(series: pd.Series) -> pd.Series:
    """Strip thousand-separator commas, currency symbols, and whitespace before float cast."""
    cleaned = (
        series.fillna("")
        .astype(str)
        .str.strip()
        .str.replace(",", "", regex=False)
        .str.replace(r"[^\d.-]", "", regex=True)
    )
    return pd.to_numeric(cleaned, errors="coerce")


def normalize_region_dynamic(series: pd.Series) -> pd.Series:
    """
    #4 (BUG 2 FIXED): Strip periods first so 'E.M.E.A' -> 'EMEA',
    then normalize punctuation/case and map via regex patterns.
    """
    norm = (
        series.fillna("")
        .astype(str)
        .str.upper()
        .str.replace(".", "", regex=False)
        .str.replace(r"[,\-_/]+", " ", regex=True)
        .str.replace(r"\s+", " ", regex=True)
        .str.strip()
    )
    return np.select(
        [
            norm.str.contains(r"\b(?:AMER|AMERICAS|NORTH AMERICA|SOUTH AMERICA|LATAM|NA|US|USA)\b", regex=True),
            norm.str.contains(r"\b(?:EURO|EUROPE|EMEA|UK|GB)\b", regex=True),
            norm.str.contains(r"\b(?:ASIA|APAC|PACIFIC|INDIA|CHINA)\b", regex=True),
        ],
        [
            "Americas",
            "EMEA",
            "APAC",
        ],
        default=series.fillna("Unknown").astype(str).str.strip(),
    )


def build_complete_fx_rates(fx_raw: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """
    #1 (Inverted FX), #2 (Duplicate FX), #3 (Missing FX):
    - Dynamically detects & inverts local-per-USD rates via 10x currency median (e.g., INR 2026-04 = 73.828 -> 1/73.828)
    - Deduplicates (from_currency, rate_month) by averaging conflicting rows (e.g., EUR 2026-03)
    - Builds full Cartesian product (all_currencies x all_months) and linearly interpolates missing months (e.g., BRL 2026-05)
    """
    df = fx_raw.copy()
    curr_col = "from_currency" if "from_currency" in df.columns else "currency"
    rate_col = "avg_rate" if "avg_rate" in df.columns else "usd_rate"

    df[curr_col] = df[curr_col].fillna("").astype(str).str.strip().str.upper()
    df["rate_month"] = df["rate_month"].fillna("").astype(str).str.strip()
    df[rate_col] = clean_numeric_series(df[rate_col])

    # Dynamic Fix A: Invert local-per-USD quotes (> 10x currency median)
    curr_median = df.groupby(curr_col)[rate_col].transform("median")
    inv_mask = (df[rate_col] / curr_median) > 10.0
    inverted_rows = df[inv_mask].copy()
    df.loc[inv_mask, rate_col] = 1.0 / df.loc[inv_mask, rate_col]

    # Dynamic Fix B: Deduplicate (currency, rate_month) via mean
    dup_fx_count = int(df.duplicated(subset=[curr_col, "rate_month"]).sum())
    df = df.groupby([curr_col, "rate_month"], as_index=False)[rate_col].mean()

    # Dynamic Fix C: Cartesian grid (all_currencies x all_months) + linear interpolation
    all_currencies = sorted(df[curr_col].dropna().unique())
    all_months = (
        pd.period_range(df["rate_month"].min(), df["rate_month"].max(), freq="M")
        .astype(str)
        .tolist()
    )
    grid = pd.MultiIndex.from_product(
        [all_currencies, all_months], names=[curr_col, "rate_month"]
    ).to_frame(index=False)

    fx_full = grid.merge(df, on=[curr_col, "rate_month"], how="left")
    fx_full = fx_full.sort_values([curr_col, "rate_month"]).reset_index(drop=True)

    missing_mask = fx_full[rate_col].isna()
    fx_full["fx_dq_flag"] = np.where(missing_mask, "IMPUTED_FX_RATE", "OK")

    fx_full[rate_col] = (
        fx_full.groupby(curr_col)[rate_col]
        .transform(lambda s: s.interpolate(method="linear").bfill().ffill())
    )

    if "USD" not in fx_full[curr_col].values:
        usd_rows = pd.DataFrame({
            curr_col: "USD",
            "rate_month": all_months,
            rate_col: 1.0,
            "fx_dq_flag": "OK",
        })
        fx_full = pd.concat([fx_full, usd_rows], ignore_index=True)

    fx_clean = fx_full.rename(columns={curr_col: "from_currency", rate_col: "avg_rate_num"})
    fx_clean["to_currency"] = "USD"
    fx_meta = {
        "inverted_rows": inverted_rows,
        "dup_fx_count": dup_fx_count,
        "imputed_rows": fx_clean[fx_clean["fx_dq_flag"] == "IMPUTED_FX_RATE"].copy(),
    }
    return fx_clean, fx_meta


def deduplicate_customers_dynamic(cust_raw: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, str], pd.DataFrame]:
    """#7: Dynamically collapse duplicate customer profiles into the earliest canonical customer_id."""
    df = cust_raw.copy()
    for col in df.columns:
        df[col] = df[col].fillna("").astype(str).str.strip()

    df["norm_name"] = (
        df["customer_name"]
        .str.upper()
        .str.replace(r"[^A-Z0-9 ]", "", regex=True)
        .str.replace(r"\b(INC|LLC|LTD|LIMITED|CORP|CORPORATION|CO|PLC|GMBH|SA)\b", "", regex=True)
        .str.replace(r"\s+", " ", regex=True)
        .str.strip()
    )
    df = df.sort_values("customer_id").reset_index(drop=True)

    dedup_keys = [c for c in ["norm_name", "country", "customer_segment"] if c in df.columns]
    df["canonical_customer_id"] = df.groupby(dedup_keys)["customer_id"].transform("first")

    id_map = df.set_index("customer_id")["canonical_customer_id"].to_dict()
    dup_records = df[df["customer_id"] != df["canonical_customer_id"]].copy()

    dim_customer = df.drop_duplicates(subset=["canonical_customer_id"], keep="first").reset_index(drop=True)
    dim_customer["customer_id"] = dim_customer["canonical_customer_id"]
    return dim_customer, id_map, dup_records


def detect_slash_format_per_entity(
    df: pd.DataFrame, entity_col: str, date_cols: list[str]
) -> dict[str, str]:
    """#8: Inspect slash-separated dates (DD/MM/YYYY vs MM/DD/YYYY) per company_code."""
    format_map: dict[str, str] = {}
    for entity, grp in df.groupby(entity_col, dropna=False):
        slash_vals = pd.Series(dtype=str)
        for col in date_cols:
            s = grp[col].fillna("").astype(str).str.strip()
            slash_vals = pd.concat(
                [slash_vals, s[s.str.match(r"^\d{2}/\d{2}/\d{4}$")]], ignore_index=True
            )
        if slash_vals.empty:
            format_map[entity] = "%Y-%m-%d"
            continue
        tokens = slash_vals.str.split("/", expand=True).astype(int)
        if tokens[0].max() > 12 and tokens[1].max() <= 12:
            format_map[entity] = "%d/%m/%Y"
        elif tokens[1].max() > 12 and tokens[0].max() <= 12:
            format_map[entity] = "%m/%d/%Y"
        else:
            format_map[entity] = "%d/%m/%Y"
    return format_map


def parse_mixed_dates_dynamic(
    df: pd.DataFrame, entity_col: str, date_col: str, slash_fmt_map: dict[str, str]
) -> pd.Series:
    """#8: Parse ISO dates (YYYY-MM-DD) and per-entity slash dates (DD/MM/YYYY vs MM/DD/YYYY)."""
    raw = df[date_col].fillna("").astype(str).str.strip()
    parsed = pd.Series(pd.NaT, index=df.index, dtype="datetime64[ns]")

    iso_mask = raw.str.match(r"^\d{4}-\d{2}-\d{2}$")
    parsed.loc[iso_mask] = pd.to_datetime(raw.loc[iso_mask], format="%Y-%m-%d", errors="coerce")

    slash_mask = raw.str.match(r"^\d{2}/\d{2}/\d{4}$")
    for entity, idx in df[slash_mask].groupby(entity_col).groups.items():
        fmt = slash_fmt_map.get(entity, "%d/%m/%Y")
        parsed.loc[idx] = pd.to_datetime(raw.loc[idx], format=fmt, errors="coerce")

    rem_mask = (raw != "") & parsed.isna()
    if rem_mask.any():
        parsed.loc[rem_mask] = pd.to_datetime(raw.loc[rem_mask], errors="coerce")
    return parsed


# ==============================================================================
# 2. CLEAN & TRANSFORM (ALL 17 DYNAMIC DQ FIXES + AUDIT LOG)
# ==============================================================================

def clean_and_transform(
    raw: dict[str, pd.DataFrame],
    auto_link_truncated: bool = False,
) -> tuple[dict[str, pd.DataFrame], pd.DataFrame, pd.DataFrame, pd.Timestamp]:
    load_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    recon_records = []
    audit_rows = []

    def log_dq(problem_no: str, issue: str, table: str, count: int, usd_impact: float, treatment: str) -> None:
        audit_rows.append({
            "problem_no": problem_no,
            "issue": issue,
            "table": table,
            "records_affected": int(count),
            "usd_impact": round(float(usd_impact), 2),
            "treatment": treatment,
        })

    # --- A. dim_fx_rates (#1 Inverted FX, #2 Duplicate FX, #3 Missing FX) ---
    dim_fx, fx_meta = build_complete_fx_rates(raw["fx"])
    dim_fx["load_timestamp"] = load_ts
    fx_lookup = dim_fx.set_index(["from_currency", "rate_month"])["avg_rate_num"].to_dict()

    latest_period = pd.Period(dim_fx["rate_month"].max(), freq="M")
    cutoff_date = latest_period.to_timestamp(how="end").normalize()

    log_dq("#1", "Inverted FX rate (> 10x median, e.g., INR 2026-04 = 73.828)", "fx_rates",
           len(fx_meta["inverted_rows"]), 0.0, "Dynamically inverted via 1 / avg_rate")
    log_dq("#2", "Duplicate FX rate month (e.g., EUR 2026-03)", "fx_rates",
           fx_meta["dup_fx_count"], 0.0, "Averaged duplicate (currency, rate_month) rows")
    log_dq("#3", "Missing FX rate row (e.g., BRL 2026-05)", "fx_rates",
           len(fx_meta["imputed_rows"]), 0.0, "Cartesian grid + linear interpolation")
    recon_records.append(("dim_fx_rates", len(raw["fx"]), len(dim_fx), 0, "Inverted FX fixed; dupes averaged; missing months interpolated"))

    # --- B. dim_company_codes & dim_customer_master (#4, #5, #6, #7) ---
    dim_company = raw["companies"].copy()
    for col in dim_company.columns:
        dim_company[col] = dim_company[col].str.strip()
    dim_company["region"] = normalize_region_dynamic(dim_company["region"])
    dim_company["load_timestamp"] = load_ts
    recon_records.append(("dim_company_codes", len(raw["companies"]), len(dim_company), 0, "Authoritative company hierarchy loaded"))

    dim_customer, cust_id_map, dup_cust_df = deduplicate_customers_dynamic(raw["customers"])
    dim_customer["region_clean"] = normalize_region_dynamic(dim_customer["region"])
    dim_customer["credit_limit_num"] = clean_numeric_series(dim_customer["credit_limit_usd"])
    dim_customer["dq_flag"] = np.where(
        dim_customer["credit_limit_num"] < 0,
        "NEGATIVE_CREDIT_LIMIT",
        np.where(dim_customer["payment_terms"] == "", "MISSING_PAYMENT_TERMS", "OK"),
    )
    dim_customer["load_timestamp"] = load_ts

    log_dq("#4", "Inconsistent region labels", "customer_master / company_codes",
           raw["customers"]["region"].nunique(), 0.0, "Regex normalized to Americas / EMEA / APAC; company_codes.region authoritative")
    log_dq("#5", "Blank payment_terms in customer_master", "customer_master",
           (dim_customer["payment_terms"] == "").sum(), 0.0, "Flagged MISSING_PAYMENT_TERMS; fallback NT30 when imputing due_date")
    log_dq("#6", "Negative credit_limit_usd in customer_master", "customer_master",
           (dim_customer["credit_limit_num"] < 0).sum(), 0.0, "Flagged NEGATIVE_CREDIT_LIMIT for master-data review")
    log_dq("#7", "Duplicate customer profiles (e.g., C200900-C200903)", "customer_master",
           len(dup_cust_df), 0.0, "Collapsed via normalized name + country + segment to canonical customer_id")
    recon_records.append(("dim_customer_master", len(raw["customers"]), len(dim_customer), len(dup_cust_df), "Regions standardized; duplicates collapsed; DQ flags added"))

    # --- C. fact_ar_invoices (#8, #9, #10, #11, #12) ---
    inv = raw["invoices"].copy()
    for col in inv.columns:
        inv[col] = inv[col].str.strip()

    has_comma_inv = inv["invoice_amount"].str.contains(",", regex=False)
    inv["invoice_amount_num"] = clean_numeric_series(inv["invoice_amount"])
    inv["currency"] = inv["currency"].str.upper()

    slash_fmt_map = detect_slash_format_per_entity(inv, "company_code", ["invoice_date", "due_date"])
    slash_date_rows = inv["invoice_date"].str.contains("/", regex=False) | inv["due_date"].str.contains("/", regex=False)
    inv["invoice_date_dt"] = parse_mixed_dates_dynamic(inv, "company_code", "invoice_date", slash_fmt_map)
    inv["due_date_dt"] = parse_mixed_dates_dynamic(inv, "company_code", "due_date", slash_fmt_map)

    inv_dupes = inv[inv.duplicated(keep="first")].copy()
    inv = inv.drop_duplicates(keep="first").reset_index(drop=True)
    if inv.duplicated(subset=["invoice_no"]).any():
        raise ValueError("Conflicting duplicate invoice_no records detected!")

    inv["raw_customer_id"] = inv["customer_id"]
    inv["customer_id"] = inv["customer_id"].map(cust_id_map).fillna(inv["customer_id"])

    terms_map = dim_customer.set_index("customer_id")["payment_terms"].to_dict()
    missing_due = inv["due_date_dt"].isna()
    if missing_due.any():
        def _impute_due(row: pd.Series) -> pd.Timestamp:
            term = str(terms_map.get(row["customer_id"], "")).strip().upper()
            days = int(term[2:]) if term.startswith("NT") and term[2:].isdigit() else 30
            return row["invoice_date_dt"] + pd.Timedelta(days=days)
        inv.loc[missing_due, "due_date_dt"] = inv.loc[missing_due].apply(_impute_due, axis=1)

    inv["due_date_dq_flag"] = np.where(missing_due, "IMPUTED_DUE_DATE", "OK")
    inv["customer_dq_flag"] = np.where(inv["customer_id"].isin(set(dim_customer["customer_id"])), "OK", "ORPHAN_CUSTOMER_ID")

    inv = inv.merge(
        dim_customer[["customer_id", "country", "customer_name"]].rename(columns={"country": "cust_country"}),
        on="customer_id",
        how="left",
    ).merge(
        dim_company[["company_code", "country", "region"]].rename(columns={"country": "comp_country"}),
        on="company_code",
        how="left",
    )
    inv["country"] = inv["cust_country"].replace("", np.nan).fillna(inv["comp_country"])
    inv["region"] = inv["region"].fillna("Unknown")

    inv["invoice_month"] = inv["invoice_date_dt"].dt.strftime("%Y-%m")
    inv["avg_rate_num"] = [fx_lookup[(c, m)] for c, m in zip(inv["currency"], inv["invoice_month"])]
    inv["invoice_usd"] = inv["invoice_amount_num"] * inv["avg_rate_num"]
    inv["load_timestamp"] = load_ts

    inv_dupe_usd = sum(
        r["invoice_amount_num"] * fx_lookup.get((r["currency"], r["invoice_date_dt"].strftime("%Y-%m")), 0.0)
        for _, r in inv_dupes.iterrows() if pd.notna(r["invoice_date_dt"])
    )
    log_dq("#8", "Mixed date formats (DD/MM/YYYY vs YYYY-MM-DD)", "ar_invoices",
           slash_date_rows.sum(), 0.0, f"Inferred per company_code: {slash_fmt_map}")
    log_dq("#9", "Exact duplicate invoice_no rows", "ar_invoices",
           len(inv_dupes), inv_dupe_usd, f"Dropped exact dupes ({len(raw['invoices'])} -> {len(inv)}) + PK guard")
    imputed_due_mask = inv["due_date_dq_flag"] == "IMPUTED_DUE_DATE"
    log_dq("#10", "Blank due_date values", "ar_invoices",
           imputed_due_mask.sum(), inv.loc[imputed_due_mask, "invoice_usd"].sum(), "Imputed invoice_date + payment_terms (fallback NT30)")
    orphan_mask = inv["customer_dq_flag"] == "ORPHAN_CUSTOMER_ID"
    log_dq("#11", "Orphan customer_id not in customer_master", "ar_invoices",
           orphan_mask.sum(), inv.loc[orphan_mask, "invoice_usd"].sum(), "Retained via left join; fell back to company_codes.country")
    log_dq("#12", "Comma-formatted numeric strings in ar_invoices", "ar_invoices",
           has_comma_inv.sum(), 0.0, "Stripped commas before float64 conversion")
    recon_records.append(("fact_ar_invoices", len(raw["invoices"]), len(inv), len(inv_dupes), f"{len(inv)} loaded + {len(inv_dupes)} exact dupes rejected"))

    # --- D. fact_cash_receipts (#13, #14, #15, #16, #17) ---
    rc = raw["receipts"].copy()
    for col in rc.columns:
        rc[col] = rc[col].str.strip()
    rc["amount_received_num"] = clean_numeric_series(rc["amount_received"])
    rc["currency"] = rc["currency"].str.upper()

    rc_dupes = rc[rc.duplicated(keep="first")].copy()
    rc = rc.drop_duplicates(keep="first").reset_index(drop=True)
    if rc.duplicated(subset=["receipt_id"]).any():
        raise ValueError("Conflicting duplicate receipt_id records detected!")

    rc["raw_customer_id"] = rc["customer_id"]
    rc["customer_id"] = rc["customer_id"].map(cust_id_map).fillna(rc["customer_id"])
    rc["receipt_date_dt"] = pd.to_datetime(rc["receipt_date"], format="%Y-%m-%d", errors="coerce")

    # #14: Dynamic future typo-year repair (e.g., 2062 -> 2026)
    inv_date_map = inv.set_index("invoice_no")["invoice_date_dt"].to_dict()
    min_inv_date = inv["invoice_date_dt"].min()
    rc["receipt_date_dq_flag"] = "OK"
    for idx in rc[rc["receipt_date_dt"] > cutoff_date].index:
        dt = rc.at[idx, "receipt_date_dt"]
        yr = f"{dt.year:04d}"
        try:
            cand = dt.replace(year=int(yr[:2] + yr[3] + yr[2]))
            low = inv_date_map.get(rc.at[idx, "applied_invoice_no"], min_inv_date)
            if pd.isna(low):
                low = min_inv_date
            if low <= cand <= cutoff_date:
                rc.at[idx, "receipt_date_dt"] = cand
                rc.at[idx, "receipt_date_dq_flag"] = "FIXED_YEAR_TRANSPOSITION"
            else:
                rc.at[idx, "receipt_date_dq_flag"] = "INVALID_FUTURE_DATE"
        except ValueError:
            rc.at[idx, "receipt_date_dq_flag"] = "INVALID_FUTURE_DATE"

    # #15 & #17: Classify APPLIED vs UNAPPLIED_BLANK vs UNMATCHED_TRUNCATED
    valid_inv_nos = set(inv["invoice_no"])
    ref = rc["applied_invoice_no"]
    rc["resolved_invoice_no"] = np.where(ref.isin(valid_inv_nos), ref, "")
    rc["application_status"] = np.select(
        [ref == "", ref.isin(valid_inv_nos)],
        ["UNAPPLIED_BLANK", "APPLIED"],
        default="UNMATCHED_TRUNCATED",
    )

    auto_linked = 0
    if auto_link_truncated:
        for idx in rc[rc["application_status"] == "UNMATCHED_TRUNCATED"].index:
            prefix = rc.at[idx, "applied_invoice_no"]
            candidates = inv[
                inv["invoice_no"].str.startswith(prefix)
                & (inv["customer_id"] == rc.at[idx, "customer_id"])
                & np.isclose(inv["invoice_amount_num"], rc.at[idx, "amount_received_num"], atol=0.01)
                & (inv["invoice_date_dt"] <= rc.at[idx, "receipt_date_dt"])
            ]
            if len(candidates) == 1:
                rc.at[idx, "resolved_invoice_no"] = candidates.iloc[0]["invoice_no"]
                rc.at[idx, "application_status"] = "AUTO_LINKED_TRUNCATED_REF"
                auto_linked += 1

    rc["is_applied_valid"] = rc["application_status"].isin(["APPLIED", "AUTO_LINKED_TRUNCATED_REF"])
    rc["receipt_month"] = rc["receipt_date_dt"].dt.strftime("%Y-%m")

    # Applied receipts use linked invoice FX rate; unapplied/unmatched use receipt-month FX rate
    inv_fx_lookup = inv.set_index("invoice_no")["avg_rate_num"].to_dict()
    rc["fx_rate_used"] = np.where(
        rc["is_applied_valid"],
        rc["resolved_invoice_no"].map(inv_fx_lookup),
        [fx_lookup.get((c, m), np.nan) for c, m in zip(rc["currency"], rc["receipt_month"])],
    )
    rc["amount_usd"] = rc["amount_received_num"] * rc["fx_rate_used"]

    # #16: Post-deduplication Receipt vs. Invoice customer_id mismatch
    inv_cust_map = inv.set_index("invoice_no")["customer_id"].to_dict()
    rc["invoice_customer_id"] = rc["resolved_invoice_no"].map(inv_cust_map)
    matched_rc = rc["invoice_customer_id"].notna()
    mismatch_rc = matched_rc & (rc["customer_id"] != rc["invoice_customer_id"])
    rc["cust_match_dq_flag"] = np.select(
        [mismatch_rc, matched_rc],
        ["RECEIPT_INVOICE_CUST_MISMATCH", "OK"],
        default="NOT_EVALUATED",
    )
    rc["load_timestamp"] = load_ts

    # #13 (BUG 1 FIXED): Convert rc_dupes to USD at receipt-month FX before logging
    rc_dupe_usd = sum(
        r["amount_received_num"] * fx_lookup.get((r["currency"], pd.to_datetime(r["receipt_date"]).strftime("%Y-%m")), 0.0)
        for _, r in rc_dupes.iterrows()
    )
    log_dq("#13", "Exact duplicate receipt_id rows", "cash_receipts",
           len(rc_dupes), rc_dupe_usd, f"Dropped exact dupes ({len(raw['receipts'])} -> {len(rc)}) + PK guard")
    fixed_yr = rc["receipt_date_dq_flag"] == "FIXED_YEAR_TRANSPOSITION"
    log_dq("#14", "Future typo year in receipt_date (e.g., 2062 -> 2026)", "cash_receipts",
           fixed_yr.sum(), rc.loc[fixed_yr, "amount_usd"].sum(), "Swapped last 2 year digits & validated <= cutoff")
    trunc_mask = rc["application_status"] == "UNMATCHED_TRUNCATED"
    log_dq("#15", "Truncated applied_invoice_no (missing from ar_invoices)", "cash_receipts",
           trunc_mask.sum(), rc.loc[trunc_mask, "amount_usd"].sum(), f"Held out of Open AR (auto_linked={auto_linked})")
    log_dq("#16", "Customer ID mismatch (Receipt vs. Invoice post-dedup)", "cash_receipts",
           mismatch_rc.sum(), rc.loc[mismatch_rc, "amount_usd"].sum(), "26 dup-ID mismatches resolved via #7; remaining flagged")
    unapp_mask = (rc["application_status"] == "UNAPPLIED_BLANK") & (rc["receipt_date_dt"] <= cutoff_date)
    log_dq("#17", "Unapplied cash (blank applied_invoice_no <= cutoff)", "cash_receipts",
           unapp_mask.sum(), rc.loc[unapp_mask, "amount_usd"].sum(), "Excluded from Open AR; converted at receipt-month FX")
    recon_records.append(("fact_cash_receipts", len(raw["receipts"]), len(rc), len(rc_dupes), f"{len(rc)} loaded + {len(rc_dupes)} exact dupes rejected"))

    recon_df = pd.DataFrame(recon_records, columns=["Target Table", "Rows In", "Rows Loaded", "Rows Rejected", "Audit Notes"])
    audit_df = pd.DataFrame(audit_rows)
    clean_tables = {
        "dim_company_codes": dim_company,
        "dim_customer_master": dim_customer,
        "dim_fx_rates": dim_fx,
        "fact_ar_invoices": inv,
        "fact_cash_receipts": rc,
        "rejected_ar_invoices": inv_dupes,
        "rejected_cash_receipts": rc_dupes,
    }
    return clean_tables, recon_df, audit_df, cutoff_date


# ==============================================================================
# 3. FINANCIAL ANALYSIS (MONTHLY DSO, AGING BY COUNTRY/REGION, UK BREAKDOWN)
# ==============================================================================

def run_financial_analysis(clean: dict[str, pd.DataFrame], cutoff_date: pd.Timestamp) -> dict[str, pd.DataFrame]:
    inv = clean["fact_ar_invoices"].copy()
    cr = clean["fact_cash_receipts"].copy()
    cm = clean["dim_customer_master"].copy()

    # A. Dynamic Monthly DSO (last 6 months ending at cutoff_date)
    end_period = cutoff_date.to_period("M")
    dso_rows = []
    for offset in range(5, -1, -1):
        p = end_period - offset
        end_dt = p.to_timestamp(how="end").normalize()
        start_dt = (p - 2).to_timestamp(how="start").normalize()
        days_3m = (end_dt - start_dt).days + 1
        tot_inv = inv.loc[inv["invoice_date_dt"] <= end_dt, "invoice_usd"].sum()
        tot_app = cr.loc[(cr["is_applied_valid"]) & (cr["receipt_date_dt"] <= end_dt), "amount_usd"].sum()
        open_ar = tot_inv - tot_app
        sales_3m = inv.loc[inv["invoice_date_dt"].between(start_dt, end_dt), "invoice_usd"].sum()
        dso = (open_ar / sales_3m) * days_3m if sales_3m else np.nan
        dso_rows.append({
            "Month": str(p),
            "Open_AR_USD": round(open_ar, 2),
            "Sales_3M_USD": round(sales_3m, 2),
            "Calendar_Days": days_3m,
            "DSO_Days": round(dso, 2),
        })
    dso_df = pd.DataFrame(dso_rows)

    # B. AR Aging by Country & Region (as of cutoff_date)
    inv_cut = inv[inv["invoice_date_dt"] <= cutoff_date].copy()
    applied_by_inv = (
        cr[(cr["is_applied_valid"]) & (cr["receipt_date_dt"] <= cutoff_date)]
        .groupby("resolved_invoice_no")["amount_usd"]
        .sum()
    )
    inv_cut["applied_usd"] = inv_cut["invoice_no"].map(applied_by_inv).fillna(0.0)
    inv_cut["unpaid_usd"] = inv_cut["invoice_usd"] - inv_cut["applied_usd"]
    inv_cut["days_past_due"] = (cutoff_date - inv_cut["due_date_dt"]).dt.days

    bucket_order = ["Current", "1-30", "31-60", "61-90", "90+"]
    inv_cut["bucket"] = np.select(
        [
            inv_cut["days_past_due"] <= 0,
            inv_cut["days_past_due"].between(1, 30),
            inv_cut["days_past_due"].between(31, 60),
            inv_cut["days_past_due"].between(61, 90),
            inv_cut["days_past_due"] > 90,
        ],
        bucket_order,
        default="Unknown",
    )

    def _build_aging(group_col: str) -> pd.DataFrame:
        tbl = (
            inv_cut.pivot_table(index=group_col, columns="bucket", values="unpaid_usd", aggfunc="sum", fill_value=0.0)
            .reindex(columns=bucket_order, fill_value=0.0)
        )
        tbl["Total_Unpaid_USD"] = tbl.sum(axis=1)
        tbl["Past_Due_USD"] = tbl[["1-30", "31-60", "61-90", "90+"]].sum(axis=1)
        tbl["Pct_Past_Due"] = np.where(tbl["Total_Unpaid_USD"] > 0, (tbl["Past_Due_USD"] / tbl["Total_Unpaid_USD"]) * 100, 0.0)
        return tbl.sort_values("Total_Unpaid_USD", ascending=False).round(2)

    aging_country = _build_aging("country")
    aging_region = _build_aging("region")

    # C. Unapplied / Unmatched Cash Summary (<= cutoff)
    unapplied_summary = (
        cr[(~cr["is_applied_valid"]) & (cr["receipt_date_dt"] <= cutoff_date)]
        .groupby("application_status", as_index=False)
        .agg(Receipt_Count=("receipt_id", "count"), Total_USD=("amount_usd", "sum"))
        .round(2)
    )

    # D. UK (GB) Customer Breakdown
    uk_cust = (
        inv_cut[inv_cut["country"] == "GB"]
        .pivot_table(index="customer_id", columns="bucket", values="unpaid_usd", aggfunc="sum", fill_value=0.0)
        .reindex(columns=bucket_order, fill_value=0.0)
    )
    uk_cust["Total_Unpaid_USD"] = uk_cust.sum(axis=1)
    uk_cust["Past_Due_USD"] = uk_cust[["1-30", "31-60", "61-90", "90+"]].sum(axis=1)
    uk_cust["Pct_Past_Due"] = np.where(uk_cust["Total_Unpaid_USD"] > 0, (uk_cust["Past_Due_USD"] / uk_cust["Total_Unpaid_USD"]) * 100, 0.0)
    uk_cust = (
        uk_cust.reset_index()
        .merge(cm[["customer_id", "customer_name"]], on="customer_id", how="left")
        .fillna({"customer_name": "Unknown (Orphan ID)"})
        .sort_values("Past_Due_USD", ascending=False)
        .round(2)
    )
    uk_cust["Recommended_Action"] = np.where(
        (uk_cust["Past_Due_USD"] >= 75000) | (uk_cust["90+"] >= 30000),
        "Targeted Credit Hold / Escalate",
        np.where(uk_cust["Past_Due_USD"] > 0, "Collections Follow-Up", "Keep Active (Clean / Credit)"),
    )

    return {
        "dso_df": dso_df,
        "aging_country": aging_country,
        "aging_region": aging_region,
        "unapplied_summary": unapplied_summary,
        "uk_cust": uk_cust,
    }


# ==============================================================================
# 4. CHARTS & MAIN EXECUTION
# ==============================================================================

def save_charts(results: dict[str, pd.DataFrame], out_dir: Path) -> None:
    dso_df = results["dso_df"]
    aging_country = results["aging_country"]
    uk_cust = results["uk_cust"]

    # Chart 1: Monthly DSO vs 3-Month Sales
    fig, ax1 = plt.subplots(figsize=(9, 4.5))
    ax1.bar(dso_df["Month"], dso_df["Sales_3M_USD"] / 1e6, color="#D9E1F2", width=0.5)
    ax1.set_ylabel("3-Month Rolling Sales ($ Millions)", color="#4B5563")
    ax2 = ax1.twinx()
    ax2.plot(dso_df["Month"], dso_df["DSO_Days"], color="#1F4E78", marker="o", linewidth=2.5, markersize=8)
    ax2.set_ylabel("DSO (Days)", color="#1F4E78", fontweight="bold")
    ax2.grid(False)
    for _, row in dso_df.iterrows():
        ax2.annotate(f"{row['DSO_Days']:.2f}d", (row["Month"], row["DSO_Days"]),
                     textcoords="offset points", xytext=(0, 9), ha="center", fontweight="bold", color="#1F4E78")
    plt.title("Monthly DSO Trend vs. 3-Month Rolling Sales", fontsize=13, fontweight="bold", pad=12)
    fig.tight_layout()
    fig.savefig(out_dir / "chart_01_monthly_dso.png")
    plt.close(fig)

    # Chart 2: Country Aging Composition & % Past Due
    fig, axes = plt.subplots(1, 2, figsize=(14, 5))
    plot_df = aging_country.sort_values("Past_Due_USD", ascending=True)
    axes[0].barh(plot_df.index, plot_df["Current"] / 1e6, color="#9DC3E6", label="Current")
    axes[0].barh(plot_df.index, plot_df["Past_Due_USD"] / 1e6, left=plot_df["Current"] / 1e6, color="#C00000", label="Past Due")
    axes[0].set_xlabel("Unpaid AR ($ Millions)")
    axes[0].set_title("Unpaid AR Composition by Country (USD)", fontweight="bold")
    axes[0].legend(loc="lower right")

    pct_df = aging_country.sort_values("Pct_Past_Due", ascending=True)
    colors = ["#C00000" if c == "GB" else ("#2E75B6" if c == "IN" else "#7F8C8D") for c in pct_df.index]
    bars = axes[1].barh(pct_df.index, pct_df["Pct_Past_Due"], color=colors)
    axes[1].set_xlabel("% Past Due")
    axes[1].set_title("% Past Due by Country", fontweight="bold")
    for bar in bars:
        w = bar.get_width()
        axes[1].annotate(f"{w:.1f}%", (w, bar.get_y() + bar.get_height() / 2), xytext=(5, 0),
                         textcoords="offset points", va="center", fontweight="bold")
    fig.tight_layout()
    fig.savefig(out_dir / "chart_02_ar_aging_by_country.png")
    plt.close(fig)

    # Chart 3: UK Customer Past Due Breakdown
    fig, ax = plt.subplots(figsize=(10, 5.5))
    uk_plot = uk_cust[uk_cust["Past_Due_USD"] > 0].sort_values("Past_Due_USD", ascending=True)
    bar_colors = ["#C00000" if a.startswith("Targeted") else "#ED7D31" for a in uk_plot["Recommended_Action"]]
    bars = ax.barh(uk_plot["customer_name"], uk_plot["Past_Due_USD"] / 1e3, color=bar_colors)
    ax.set_xlabel("Past Due Balance ($ Thousands USD)")
    ax.set_title("UK Customers with Past Due Balances", fontweight="bold")
    for bar in bars:
        w = bar.get_width()
        ax.annotate(f"${w:,.1f}K", (w, bar.get_y() + bar.get_height() / 2), xytext=(5, 0),
                    textcoords="offset points", va="center", fontsize=9)
    fig.tight_layout()
    fig.savefig(out_dir / "chart_03_uk_customer_delinquency.png")
    plt.close(fig)


def main() -> None:
    data_dir = resolve_input_dir()
    out_dir = Path("analysis_output")
    out_dir.mkdir(exist_ok=True)

    raw = load_raw_files(data_dir)
    clean, recon_df, audit_df, cutoff_date = clean_and_transform(raw, auto_link_truncated=False)

    print("\n================ 1. ETL ROW RECONCILIATION ================")
    print(recon_df.to_string(index=False))

    print("\n================ 2. UNIFIED DATA QUALITY AUDIT LOG (ALL 17 CHECKS) ================")
    print(audit_df.to_string(index=False))

    results = run_financial_analysis(clean, cutoff_date)
    print("\n================ 3. MONTHLY DSO (6-MONTH TREND) ================")
    print(results["dso_df"].to_string(index=False))

    print(f"\n================ 4. AR AGING BY COUNTRY (AS OF {cutoff_date.strftime('%Y-%m-%d')}, USD) ================")
    print(results["aging_country"].to_string())

    print(f"\n================ 5. AR AGING BY REGION (AS OF {cutoff_date.strftime('%Y-%m-%d')}, USD) ================")
    print(results["aging_region"].to_string())

    print("\n================ 6. UNAPPLIED & UNMATCHED CASH (EXCLUDED FROM OPEN AR) ================")
    print(results["unapplied_summary"].to_string(index=False))

    print("\n================ 7. UK (GB) CUSTOMER BREAKDOWN ================")
    cols = ["customer_id", "customer_name", "Current", "1-30", "31-60", "61-90", "90+", "Past_Due_USD", "Pct_Past_Due", "Recommended_Action"]
    print(results["uk_cust"][cols].to_string(index=False))

    # Save cleaned tables, audit log, KPI summaries, and PNG charts
    for name, df in clean.items():
        df.to_csv(out_dir / f"{name}.csv", index=False)
    audit_df.to_csv(out_dir / "dq_audit_log_17_checks.csv", index=False)
    results["dso_df"].to_csv(out_dir / "kpi_monthly_dso.csv", index=False)
    results["aging_country"].to_csv(out_dir / "kpi_ar_aging_by_country.csv")
    results["aging_region"].to_csv(out_dir / "kpi_ar_aging_by_region.csv")
    results["uk_cust"].to_csv(out_dir / "kpi_uk_customer_aging.csv", index=False)
    save_charts(results, out_dir)

    print(f"\nAll clean CSVs, audit log, KPI outputs, and PNG charts saved to: {out_dir.resolve()}")


if __name__ == "__main__":
    main()
