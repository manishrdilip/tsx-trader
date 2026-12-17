"""Read-only adapter for the checksummed EODHD vault."""

import csv
import gzip
import hashlib
import json
import math
import sqlite3
from collections import Counter
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd


LAB = Path(__file__).resolve().parents[3]
MARKETS = {"CA": ("TO", "V"), "US": ("US",)}
BAR_FIELDS = ("open", "high", "low", "close", "adjusted_close", "volume")
FUNDAMENTAL_SECTIONS = {
    "Balance_Sheet": (
        "totalCurrentAssets", "totalCurrentLiabilities", "totalLiab", "totalAssets",
        "longTermDebt", "totalStockholderEquity", "intangibleAssets", "goodWill",
        "preferredStockTotalEquity", "cash", "inventory", "netReceivables",
        "commonStockSharesOutstanding", "shortLongTermDebtTotal",
    ),
    "Income_Statement": (
        "totalRevenue", "netIncome", "netIncomeApplicableToCommonShares", "ebit",
        "incomeBeforeTax", "interestExpense", "discontinuedOperations",
        "extraordinaryItems", "nonRecurring",
    ),
    "Cash_Flow": (
        "totalCashFromOperatingActivities", "capitalExpenditures", "dividendsPaid",
        "salePurchaseOfStock", "issuanceOfCapitalStock",
    ),
}
SETTLEMENT_FILE = Path("results/final-timing-v1/actions.csv")


def _day(value):
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        return None


def _inside(day, start, end):
    return day is not None and (start is None or day >= start) and (end is None or day <= end)


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return number if math.isfinite(number) else None


class LocalData:
    """Use the local manifest and verified archives without contacting the provider."""

    def __init__(self, lab_root=LAB, *, verify_hashes=True):
        self.root = Path(lab_root).resolve()
        self.vault = self.root / "data-vault"
        manifest = self.vault / "manifest.sqlite3"
        self.db = sqlite3.connect(manifest.as_uri() + "?mode=ro", uri=True, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.verify_hashes = verify_hashes
        self._catalogs = {}
        self._bulk = {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        self.db.close()

    def _object(self, object_id):
        row = self.db.execute(
            """SELECT id, group_name, status, rows, first_date, last_date, file, sha256,
                      finished_utc, params FROM files WHERE id=?""",
            (object_id,),
        ).fetchone()
        if row is None:
            return {"id": object_id, "status": "missing"}
        source = dict(row)
        params = json.loads(source.pop("params") or "{}")
        source["requested_from"] = params.get("from")
        source["requested_to"] = params.get("to") or params.get("date")
        return source

    def _data(self, source):
        if source["status"] != "saved":
            return None
        path = (self.vault / source["file"]).resolve()
        if not path.is_relative_to(self.vault):
            raise ValueError(f"Vault object outside archive: {source['id']}")
        compressed = path.read_bytes()
        if self.verify_hashes and hashlib.sha256(compressed).hexdigest() != source["sha256"]:
            raise ValueError(f"Vault checksum failure: {source['id']}")
        payload = json.loads(gzip.decompress(compressed))
        if payload["id"] != source["id"]:
            raise ValueError(f"Vault identity mismatch: {source['id']}")
        return payload["data"]

    def _listings(self, venue):
        if venue in self._catalogs:
            return self._catalogs[venue]
        listings = {}
        for status in ("delisted", "active"):
            source = self._object(f"universe/{venue}_{status}")
            for entry in self._data(source) or []:
                code = str(entry.get("Code") or "").strip().upper()
                if not code:
                    continue
                previous = listings.get(code)
                isin = entry.get("Isin") or None
                delisted = status == "delisted"
                listings[code] = {
                    "symbol": f"{code}.{venue}",
                    "code": code,
                    "venue": venue,
                    "currency": str(entry.get("Currency") or "").upper(),
                    "exchange": entry.get("Exchange"),
                    "delisted": delisted,
                    "type": entry.get("Type"),
                    "isin": isin,
                    "catalog_conflict": previous is not None and (
                        previous["catalog_conflict"] or previous["isin"] != isin
                        or previous["delisted"] != delisted
                    ),
                    "catalog_id": source["id"],
                }
        self._catalogs[venue] = listings
        return listings

    def universe(self, market="CA"):
        """Return common stocks in native listing currency and archived status."""
        if market not in MARKETS:
            raise ValueError(f"Unsupported local universe: {market}")
        currency = "CAD" if market == "CA" else "USD"
        rows = [
            row for venue in MARKETS[market] for row in self._listings(venue).values()
            if str(row["type"]).lower() == "common stock" and row["currency"] == currency
        ]
        return sorted(rows, key=lambda row: row["symbol"])

    def _market_objects(self, kind, symbol):
        code, venue = symbol.rsplit(".", 1)
        states = ("active",)
        if venue in ("TO", "V", "US"):
            listing = self._listings(venue).get(code)
            states = ("delisted", "active") if listing and listing["delisted"] else ("active", "delisted")
        return [self._object(f"{kind}_{venue}_{state}/{symbol}") for state in states]

    def _bulk_row(self, symbol, start, end):
        code, venue = symbol.rsplit(".", 1)
        if venue not in ("TO", "V", "US"):
            return None
        if venue not in self._bulk:
            source = self._object(f"final_exchange_session/{venue}")
            if not _inside(source.get("last_date"), start, end):
                return None
            rows = self._data(source) or []
            self._bulk[venue] = source, {row["code"].upper(): row for row in rows}
        source, lookup = self._bulk[venue]
        row = lookup.get(code)
        if row and _inside(_day(row["date"]), start, end):
            return source, row
        return None

    def bars(self, symbol, start=None, end=None):
        """Return vendor OHLCV for execution without forward filling or reverse filters."""
        symbol = symbol.upper()
        start, end = _day(start), _day(end)
        reference = self._object(f"daily_reference/{symbol}")
        choices = [reference, *self._market_objects("daily", symbol)]
        primary = next((source for source in choices if source["status"] == "saved"), None)
        raw = self._data(primary) if primary is not None else []
        final = self._object(f"daily_final_reference/{symbol}")
        supplement = (self._data(final) or []) if _inside(final.get("last_date"), start, end) else []
        if not supplement:
            bulk = self._bulk_row(symbol, start, end)
            if bulk:
                final, row = bulk
                supplement = [row]
        rows = {}
        duplicate = 0
        for row in raw:
            day = _day(row.get("date"))
            if _inside(day, start, end):
                duplicate += int(day in rows)
                rows[day] = row
        for row in supplement:
            day = _day(row.get("date"))
            if _inside(day, start, end):
                rows[day] = row
        sessions = sorted(rows)
        frame = pd.DataFrame(
            [[_number(rows[day].get(field)) for field in BAR_FIELDS] for day in sessions],
            index=pd.DatetimeIndex(sessions, name="date"),
            columns=BAR_FIELDS,
            dtype=float,
        )
        for field in ("open", "high", "low", "close", "adjusted_close"):
            frame[field] = frame[field].where(frame[field] > 0)
        frame["volume"] = frame["volume"].where(frame["volume"] >= 0)
        bad = (
            (frame.high < frame.low)
            | (frame.open < frame.low) | (frame.open > frame.high)
            | (frame.close < frame.low) | (frame.close > frame.high)
        )
        frame.loc[bad, ["open", "high", "low", "close", "adjusted_close"]] = np.nan
        frame.attrs.update(
            status=("saved" if primary or supplement else next(
                (source["status"] for source in choices if source["status"] != "missing"), "missing"
            )),
            sources=[entry for entry in (primary, final if supplement else None) if entry],
            quality={
                "duplicate_primary_sessions": duplicate,
                "inconsistent_ohlc_sessions": int(bad.sum()),
                "missing_open_sessions": int(frame.open.isna().sum()),
                "missing_close_sessions": int(frame.close.isna().sum()),
                "zero_volume_sessions": int((frame.volume == 0).sum()),
            },
        )
        return frame

    def actions(self, symbol, start=None, end=None):
        """Return observations and distinguish empty replies from unavailable coverage."""
        symbol = symbol.upper()
        start, end = _day(start), _day(end)
        output = {"splits": [], "dividends": [], "coverage": {}}
        for kind in ("splits", "dividends"):
            candidates = self._market_objects(kind, symbol)
            source = next((item for item in candidates if item["status"] != "missing"), candidates[0])
            dropped = 0
            for item in self._data(source) or []:
                day = _day(item.get("date"))
                if day is None:
                    dropped += 1
                    continue
                if not _inside(day, start, end):
                    continue
                if kind == "splits":
                    a, _, b = str(item.get("split")).partition("/")
                    a, b = _number(a), _number(b)
                    ratio = a / b if a and b and a > 0 and b > 0 else 0
                    if not math.isfinite(ratio) or ratio <= 0:
                        dropped += 1
                        continue
                    result = {"date": day, "ratio": ratio}
                else:
                    amount = _number(item.get("unadjustedValue"))
                    if amount is None or amount < 0:
                        dropped += 1
                        continue
                    result = {
                        "date": day,
                        "amount": amount,
                        "payment_date": _day(item.get("paymentDate")),
                        "currency": item.get("currency") or None,
                    }
                output[kind].append(result)
            output[kind].sort(key=lambda row: row["date"])
            output["coverage"][kind] = {**source, "invalid_rows": dropped}
        return output

    def fundamentals(self, symbol, end=None):
        """Join statement sections without imputing values or opening future-dated rows."""
        symbol = symbol.upper()
        cutoff = _day(end)
        source = self._object(f"fundamentals/{symbol}")
        payload = self._data(source) or {}
        financials = payload.get("Financials") or {}
        sector = (payload.get("General") or {}).get("Sector")
        output = []
        for frequency in ("yearly", "quarterly"):
            sections = {
                section: (financials.get(section) or {}).get(frequency) or {}
                for section in FUNDAMENTAL_SECTIONS
            }
            periods = sorted({period for records in sections.values() for period in records})
            for raw_period in periods:
                period = _day(raw_period)
                if not _inside(period, None, cutoff):
                    continue
                dates, values, currencies = {}, {}, set()
                for section, fields in FUNDAMENTAL_SECTIONS.items():
                    item = sections[section].get(raw_period) or {}
                    values.update({field: _number(item.get(field)) for field in fields})
                    if item:
                        filing = _day(item.get("filing_date"))
                        dates[section] = filing if filing and filing >= period else None
                        currency = item.get("currency_symbol")
                        if currency:
                            currencies.add(str(currency).upper())
                if cutoff and any(filing and filing > cutoff for filing in dates.values()):
                    continue
                filing = max(dates.values()) if dates and all(dates.values()) else None
                output.append({
                    "sym": symbol, "freq": frequency[0], "period": period,
                    "filing_date": filing,
                    "cur": next(iter(currencies)) if len(currencies) == 1 else None,
                    "source_filing_dates": dates,
                    "currency_conflict": len(currencies) > 1,
                    "sector": sector,
                    "sector_vintage": "current_vendor_metadata",
                    "source_id": source["id"],
                    "source_sha256": source.get("sha256"),
                    "source_status": source["status"],
                    "data_vintage": "latest_values_not_independently_point_in_time",
                    **values,
                })
        return output

    def fx(self, dates, symbol="USDCAD.FOREX", max_staleness_days=7):
        """Use the strictly prior dated vendor close to mark USD in CAD."""
        target = pd.DatetimeIndex(dates)
        if not len(target):
            return pd.Series(dtype=float, index=target, name=symbol)
        begin = target.min() - pd.Timedelta(days=max_staleness_days)
        bars = self.bars(symbol, begin, target.max())
        prices = bars.close.dropna()
        observations = pd.merge_asof(
            pd.DataFrame({"date": target}).sort_values("date"),
            prices.rename("rate").rename_axis("date").reset_index(),
            on="date", direction="backward", allow_exact_matches=False,
            tolerance=pd.Timedelta(days=max_staleness_days),
        ).set_index("date")["rate"].reindex(target).rename(symbol)
        observations.attrs.update(bars.attrs)
        return observations

    def settlements(self, market="CA"):
        """Read prior local US issuer evidence while retaining unresolved terms."""
        if market == "CA":
            return []
        if market != "US":
            raise ValueError(f"Unsupported settlements market: {market}")
        path = self.root / SETTLEMENT_FILE
        if not path.is_file():
            return []
        with path.open(encoding="utf-8-sig", newline="") as stream:
            return [
                {
                    "symbol": row["symbol"], "date": _day(row["effective_date"]),
                    "credit_date": _day(row["first_credit_session"]), "currency": "USD",
                    "cash": _number(row["cash_usd"]), "successor": row["successor"] or None,
                    "successor_ratio": _number(row["ratio"]), "source": row["source"],
                    "status": row["status"].strip().lower(), "evidence_status": row["status"],
                }
                for row in csv.DictReader(stream)
            ]

    def inventory(self):
        """Count eligible symbols and manifest objects by observed status."""
        markets = {}
        for market in MARKETS:
            rows = self.universe(market)
            counts = {kind: Counter() for kind in ("daily", "splits", "dividends", "fundamentals")}
            coverage = {}
            for row in rows:
                symbol = row["symbol"]
                for kind in ("daily", "splits", "dividends"):
                    records = self._market_objects(kind, symbol)
                    item = next((obj for obj in records if obj["status"] != "missing"), records[0])
                    status = item["status"]
                    counts[kind][status] += 1
                    if item.get("first_date"):
                        first, last = item["first_date"], item["last_date"]
                        key = f"{kind}:{status}"
                        before = coverage.get(key, (first, last))
                        coverage[key] = (min(before[0], first), max(before[1], last))
                counts["fundamentals"][self._object(f"fundamentals/{symbol}")["status"]] += 1
            markets[market] = {
                "common_stock_symbols": len(rows),
                "delisted_catalog_symbols": sum(row["delisted"] for row in rows),
                "ambiguous_catalog_symbols": sum(row["catalog_conflict"] for row in rows),
                "objects_by_manifest_status": {key: dict(counter) for key, counter in counts.items()},
                "observed_object_dates": coverage,
                "settlement_evidence_rows": len(self.settlements(market)),
            }
        return {
            "source": "data-vault/manifest.sqlite3",
            "markets": markets,
            "reference": {symbol: self._object(f"daily_reference/{symbol}")
                          for symbol in ("XIU.TO", "SPY.US", "USDCAD.FOREX")},
            "latest_value_fundamental_limit": (
                "EODHD filing dates accompany the latest values. The local archive does not "
                "distinguish original from restated values."
            ),
            "terminal_limit": "Catalog status supplies neither an effective date nor cash settlement.",
        }
