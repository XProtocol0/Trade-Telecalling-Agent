"""Load the synthetic Marico workbook into typed records and a SQLite database.

Usage:
    python -m agent.data_loader            # build data/marico.db and print the quality report
    python -m agent.data_loader --report docs/data_quality_report.md

The workbook is the source of truth. SQLite is a convenience copy so later phases
(API, dashboard) can query it; `get_store()` rebuilds it whenever the workbook changes.
"""

from __future__ import annotations

import argparse
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from pathlib import Path

from agent.outcomes import OUTCOME_SCHEMA

from agent import config

# --------------------------------------------------------------------------- records


@dataclass(frozen=True)
class Retailer:
    retailer_id: str
    name: str
    city: str
    state: str
    preferred_language: str
    outlet_type: str
    segment: str
    distributor_id: str
    contact_id: str
    est_monthly_sales_inr: int


_PACK_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(ml|litre|liter|l|g|kg)\s*$", re.I)
_UNIT_TO_BASE = {"ml": ("volume", 1), "l": ("volume", 1000), "litre": ("volume", 1000),
                 "liter": ("volume", 1000), "g": ("weight", 1), "kg": ("weight", 1000)}


@dataclass(frozen=True)
class Product:
    sku_id: str
    brand: str
    product_name: str
    pack_size: str
    category: str
    mrp_inr: float
    billing_price_inr: float
    selling_unit: str
    moq_units: int

    @property
    def measure(self) -> tuple[str, float] | None:
        """('volume', ml) or ('weight', g) for one selling unit, parsed from Pack_Size."""
        m = _PACK_RE.match(self.pack_size)
        if not m:
            return None
        kind, factor = _UNIT_TO_BASE[m.group(2).lower()]
        return kind, float(m.group(1)) * factor

    @property
    def display_name(self) -> str:
        return f"{self.product_name} {self.pack_size}"


@dataclass(frozen=True)
class PurchaseRecord:
    transaction_id: str
    retailer_id: str
    sku_id: str
    order_date: date
    last_qty: int
    previous_qty: int
    avg_monthly_qty: float
    days_since_last_order: int


@dataclass(frozen=True)
class InventoryRecord:
    distributor_id: str
    sku_id: str
    available_units: int
    stock_status: str
    last_updated: date


@dataclass(frozen=True)
class Preference:
    retailer_id: str
    calling_window: tuple[str, str]  # ("15:00", "17:00")
    preferred_language: str
    preferred_brands: tuple[str, ...]
    purchase_frequency_days: int
    typical_order_value_inr: float
    cross_sell_opportunity: str
    do_not_call: bool


@dataclass(frozen=True)
class Scenario:
    scenario_id: str
    name: str
    setup: str
    expected_behaviour: str
    pass_criteria: str


@dataclass
class DataStore:
    retailers: dict[str, Retailer]
    products: dict[str, Product]
    history: dict[str, list[PurchaseRecord]]
    inventory: dict[tuple[str, str], InventoryRecord]
    preferences: dict[str, Preference]
    scenarios: list[Scenario]
    readme: dict[str, str]
    as_of_date: date
    source: str = ""
    _history_index: dict[tuple[str, str], PurchaseRecord] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self._history_index = {(r.retailer_id, r.sku_id): r
                               for rows in self.history.values() for r in rows}

    # -- lookups ------------------------------------------------------------
    def retailer(self, retailer_id: str) -> Retailer:
        return self.retailers[retailer_id]

    def product(self, sku_id: str) -> Product:
        return self.products[sku_id]

    def preference(self, retailer_id: str) -> Preference:
        return self.preferences[retailer_id]

    def history_for(self, retailer_id: str) -> list[PurchaseRecord]:
        return self.history.get(retailer_id, [])

    def history_row(self, retailer_id: str, sku_id: str) -> PurchaseRecord | None:
        return self._history_index.get((retailer_id, sku_id))

    def stock(self, distributor_id: str, sku_id: str) -> InventoryRecord | None:
        return self.inventory.get((distributor_id, sku_id))

    def stock_for_retailer(self, retailer_id: str, sku_id: str) -> InventoryRecord | None:
        """Stock at the distributor mapped to this retailer (the data-use rule)."""
        return self.stock(self.retailer(retailer_id).distributor_id, sku_id)


# --------------------------------------------------------------------------- workbook reading

SHEET_COLUMNS = {
    "Retailer_Master": ["Retailer_ID", "Retailer_Name", "City", "State", "Preferred_Language",
                        "Outlet_Type", "Retailer_Segment", "Distributor_ID",
                        "Synthetic_Contact_ID", "Estimated_Monthly_Sales_INR"],
    "Product_Master": ["SKU_ID", "Brand", "Product_Name", "Pack_Size", "Category", "MRP_INR",
                       "Distributor_Billing_Price_INR", "Selling_Unit", "MOQ_Units"],
    "Purchase_History": ["Transaction_ID", "Retailer_ID", "SKU_ID", "Order_Date",
                         "Last_Order_Quantity_Units", "Previous_Order_Quantity_Units",
                         "Average_Monthly_Quantity_Units", "Days_Since_Last_Order"],
    "Distributor_Inventory": ["Distributor_ID", "SKU_ID", "Available_Stock_Units",
                              "Stock_Status", "Last_Updated"],
    "Retailer_Preferences": ["Retailer_ID", "Preferred_Calling_Window", "Preferred_Language",
                             "Preferred_Brands", "Purchase_Frequency_Days",
                             "Typical_Order_Value_INR", "Cross_Sell_Opportunity",
                             "Do_Not_Call_Flag"],
    "Call_Scenarios": ["Scenario_ID", "Scenario_Name", "Retailer_Statement_or_Setup",
                       "Expected_Agent_Behaviour", "Pass_Criteria"],
}


class DataError(ValueError):
    pass


def _to_date(value) -> date:
    from datetime import datetime

    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value).strip()[:10])


def _rows(wb, sheet: str) -> list[dict]:
    if sheet not in wb.sheetnames:
        raise DataError(f"Workbook is missing sheet {sheet!r}")
    raw = list(wb[sheet].iter_rows(values_only=True))
    header = [str(h).strip() if h is not None else "" for h in raw[0]]
    missing = [c for c in SHEET_COLUMNS[sheet] if c not in header]
    if missing:
        raise DataError(f"Sheet {sheet!r} is missing columns: {missing}")
    out = []
    for row in raw[1:]:
        if row is None or all(v is None or str(v).strip() == "" for v in row):
            continue
        out.append({h: (v.strip() if isinstance(v, str) else v) for h, v in zip(header, row)})
    return out


def _parse_window(text: str) -> tuple[str, str]:
    start, end = (part.strip() for part in str(text).split("-"))
    return start, end


def load_workbook(path: Path | str | None = None) -> DataStore:
    import openpyxl  # imported lazily so SQLite-only use does not need it

    path = Path(path or config.WORKBOOK_PATH)
    if not path.exists():
        raise FileNotFoundError(f"Workbook not found at {path}. Set MARICO_WORKBOOK.")
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        retailers = {r["Retailer_ID"]: Retailer(
            retailer_id=r["Retailer_ID"], name=r["Retailer_Name"], city=r["City"],
            state=r["State"], preferred_language=r["Preferred_Language"],
            outlet_type=r["Outlet_Type"], segment=r["Retailer_Segment"],
            distributor_id=r["Distributor_ID"], contact_id=r["Synthetic_Contact_ID"],
            est_monthly_sales_inr=int(r["Estimated_Monthly_Sales_INR"]),
        ) for r in _rows(wb, "Retailer_Master")}

        products = {r["SKU_ID"]: Product(
            sku_id=r["SKU_ID"], brand=r["Brand"], product_name=r["Product_Name"],
            pack_size=r["Pack_Size"], category=r["Category"], mrp_inr=float(r["MRP_INR"]),
            billing_price_inr=float(r["Distributor_Billing_Price_INR"]),
            selling_unit=r["Selling_Unit"], moq_units=int(r["MOQ_Units"] or 1),
        ) for r in _rows(wb, "Product_Master")}

        history: dict[str, list[PurchaseRecord]] = defaultdict(list)
        for r in _rows(wb, "Purchase_History"):
            history[r["Retailer_ID"]].append(PurchaseRecord(
                transaction_id=r["Transaction_ID"], retailer_id=r["Retailer_ID"],
                sku_id=r["SKU_ID"], order_date=_to_date(r["Order_Date"]),
                last_qty=int(r["Last_Order_Quantity_Units"]),
                previous_qty=int(r["Previous_Order_Quantity_Units"]),
                avg_monthly_qty=float(r["Average_Monthly_Quantity_Units"]),
                days_since_last_order=int(r["Days_Since_Last_Order"]),
            ))

        inventory = {(r["Distributor_ID"], r["SKU_ID"]): InventoryRecord(
            distributor_id=r["Distributor_ID"], sku_id=r["SKU_ID"],
            available_units=int(r["Available_Stock_Units"]), stock_status=r["Stock_Status"],
            last_updated=_to_date(r["Last_Updated"]),
        ) for r in _rows(wb, "Distributor_Inventory")}

        preferences = {r["Retailer_ID"]: Preference(
            retailer_id=r["Retailer_ID"],
            calling_window=_parse_window(r["Preferred_Calling_Window"]),
            preferred_language=r["Preferred_Language"],
            preferred_brands=tuple(b.strip() for b in str(r["Preferred_Brands"]).split(",") if b.strip()),
            purchase_frequency_days=int(r["Purchase_Frequency_Days"]),
            typical_order_value_inr=float(r["Typical_Order_Value_INR"]),
            cross_sell_opportunity=r["Cross_Sell_Opportunity"],
            do_not_call=str(r["Do_Not_Call_Flag"]).strip().lower() in {"yes", "y", "true", "1"},
        ) for r in _rows(wb, "Retailer_Preferences")}

        scenarios = [Scenario(
            scenario_id=r["Scenario_ID"], name=r["Scenario_Name"],
            setup=r["Retailer_Statement_or_Setup"],
            expected_behaviour=r["Expected_Agent_Behaviour"], pass_criteria=r["Pass_Criteria"],
        ) for r in _rows(wb, "Call_Scenarios")]

        readme = {}
        if "README" in wb.sheetnames:
            for row in wb["README"].iter_rows(values_only=True):
                if row and row[0]:
                    readme[str(row[0]).strip()] = str(row[1]).strip() if len(row) > 1 and row[1] else ""
    finally:
        wb.close()

    return DataStore(retailers=retailers, products=products, history=dict(history),
                     inventory=inventory, preferences=preferences, scenarios=scenarios,
                     readme=readme, as_of_date=_derive_as_of_date(history, inventory),
                     source=str(path))


def _derive_as_of_date(history, inventory) -> date:
    """Order_Date + Days_Since_Last_Order gives the date the snapshot was taken."""
    override = config.as_of_date_override()
    if override:
        return override
    implied = Counter(r.order_date + timedelta(days=r.days_since_last_order)
                      for rows in history.values() for r in rows)
    if implied:
        return implied.most_common(1)[0][0]
    snap = Counter(r.last_updated for r in inventory.values())
    return snap.most_common(1)[0][0] if snap else date.today()


# --------------------------------------------------------------------------- SQLite

_SCHEMA = """
CREATE TABLE retailers (retailer_id TEXT PRIMARY KEY, name TEXT, city TEXT, state TEXT,
    preferred_language TEXT, outlet_type TEXT, segment TEXT, distributor_id TEXT,
    contact_id TEXT, est_monthly_sales_inr INTEGER);
CREATE TABLE products (sku_id TEXT PRIMARY KEY, brand TEXT, product_name TEXT, pack_size TEXT,
    category TEXT, mrp_inr REAL, billing_price_inr REAL, selling_unit TEXT, moq_units INTEGER);
CREATE TABLE purchase_history (transaction_id TEXT PRIMARY KEY, retailer_id TEXT, sku_id TEXT,
    order_date TEXT, last_qty INTEGER, previous_qty INTEGER, avg_monthly_qty REAL,
    days_since_last_order INTEGER);
CREATE TABLE inventory (distributor_id TEXT, sku_id TEXT, available_units INTEGER,
    stock_status TEXT, last_updated TEXT, PRIMARY KEY (distributor_id, sku_id));
CREATE TABLE preferences (retailer_id TEXT PRIMARY KEY, window_start TEXT, window_end TEXT,
    preferred_language TEXT, preferred_brands TEXT, purchase_frequency_days INTEGER,
    typical_order_value_inr REAL, cross_sell_opportunity TEXT, do_not_call INTEGER);
CREATE TABLE scenarios (scenario_id TEXT PRIMARY KEY, name TEXT, setup TEXT,
    expected_behaviour TEXT, pass_criteria TEXT);
CREATE TABLE readme (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""

_MASTER_TABLES = ["retailers", "products", "purchase_history", "inventory", "preferences",
                  "scenarios", "readme", "meta"]


def build_sqlite(store: DataStore, db_path: Path | str | None = None) -> Path:
    """(Re)create the master-data tables. Outcome tables (orders etc.) are left untouched."""
    db_path = Path(db_path or config.DB_PATH)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as con:
        for t in _MASTER_TABLES:
            con.execute(f"DROP TABLE IF EXISTS {t}")
        con.executescript(_SCHEMA)
        con.executescript(OUTCOME_SCHEMA)   # outcome tables + do-not-call view; no-op if present
        con.executemany("INSERT INTO retailers VALUES (?,?,?,?,?,?,?,?,?,?)",
                        [tuple(asdict(r).values()) for r in store.retailers.values()])
        con.executemany("INSERT INTO products VALUES (?,?,?,?,?,?,?,?,?)",
                        [tuple(asdict(p).values()) for p in store.products.values()])
        con.executemany("INSERT INTO purchase_history VALUES (?,?,?,?,?,?,?,?)",
                        [(r.transaction_id, r.retailer_id, r.sku_id, r.order_date.isoformat(),
                          r.last_qty, r.previous_qty, r.avg_monthly_qty, r.days_since_last_order)
                         for rows in store.history.values() for r in rows])
        con.executemany("INSERT INTO inventory VALUES (?,?,?,?,?)",
                        [(i.distributor_id, i.sku_id, i.available_units, i.stock_status,
                          i.last_updated.isoformat()) for i in store.inventory.values()])
        con.executemany("INSERT INTO preferences VALUES (?,?,?,?,?,?,?,?,?)",
                        [(p.retailer_id, p.calling_window[0], p.calling_window[1],
                          p.preferred_language, ", ".join(p.preferred_brands),
                          p.purchase_frequency_days, p.typical_order_value_inr,
                          p.cross_sell_opportunity, int(p.do_not_call))
                         for p in store.preferences.values()])
        con.executemany("INSERT INTO scenarios VALUES (?,?,?,?,?)",
                        [tuple(asdict(s).values()) for s in store.scenarios])
        con.executemany("INSERT INTO readme VALUES (?,?)", list(store.readme.items()))
        con.executemany("INSERT INTO meta VALUES (?,?)", [
            ("as_of_date", store.as_of_date.isoformat()), ("source", store.source)])
    return db_path


def load_from_sqlite(db_path: Path | str | None = None) -> DataStore:
    db_path = Path(db_path or config.DB_PATH)
    with sqlite3.connect(db_path) as con:
        con.row_factory = sqlite3.Row
        q = lambda sql: con.execute(sql).fetchall()  # noqa: E731
        retailers = {r["retailer_id"]: Retailer(**dict(r)) for r in q("SELECT * FROM retailers")}
        products = {r["sku_id"]: Product(**dict(r)) for r in q("SELECT * FROM products")}
        history: dict[str, list[PurchaseRecord]] = defaultdict(list)
        for r in q("SELECT * FROM purchase_history ORDER BY transaction_id"):
            d = dict(r)
            d["order_date"] = date.fromisoformat(d["order_date"])
            history[d["retailer_id"]].append(PurchaseRecord(**d))
        inventory = {}
        for r in q("SELECT * FROM inventory"):
            d = dict(r)
            d["last_updated"] = date.fromisoformat(d["last_updated"])
            inventory[(d["distributor_id"], d["sku_id"])] = InventoryRecord(**d)
        preferences = {}
        for r in q("SELECT * FROM preferences"):
            preferences[r["retailer_id"]] = Preference(
                retailer_id=r["retailer_id"], calling_window=(r["window_start"], r["window_end"]),
                preferred_language=r["preferred_language"],
                preferred_brands=tuple(b.strip() for b in r["preferred_brands"].split(",") if b.strip()),
                purchase_frequency_days=r["purchase_frequency_days"],
                typical_order_value_inr=r["typical_order_value_inr"],
                cross_sell_opportunity=r["cross_sell_opportunity"], do_not_call=bool(r["do_not_call"]))
        scenarios = [Scenario(**dict(r)) for r in q("SELECT * FROM scenarios ORDER BY scenario_id")]
        readme = {r["key"]: r["value"] for r in q("SELECT * FROM readme")}
        meta = {r["key"]: r["value"] for r in q("SELECT * FROM meta")}
    return DataStore(retailers=retailers, products=products, history=dict(history),
                     inventory=inventory, preferences=preferences, scenarios=scenarios,
                     readme=readme, as_of_date=date.fromisoformat(meta["as_of_date"]),
                     source=meta.get("source", ""))


_STORE_CACHE: DataStore | None = None


def get_store(refresh: bool = False) -> DataStore:
    """Return the shared DataStore, rebuilding SQLite if the workbook is newer."""
    global _STORE_CACHE
    if _STORE_CACHE is not None and not refresh:
        return _STORE_CACHE
    wb, db = config.WORKBOOK_PATH, config.DB_PATH
    stale = (not db.exists()) or (wb.exists() and wb.stat().st_mtime > db.stat().st_mtime)
    if refresh or stale:
        store = load_workbook(wb)
        build_sqlite(store, db)
    else:
        try:
            store = load_from_sqlite(db)
        except (sqlite3.Error, KeyError):
            store = load_workbook(wb)
            build_sqlite(store, db)
    _STORE_CACHE = store
    return store


# --------------------------------------------------------------------------- quality report


@dataclass(frozen=True)
class Finding:
    severity: str  # "error" | "warning" | "info"
    area: str
    message: str


def quality_report(store: DataStore) -> list[Finding]:
    """Data checks the agent's behaviour depends on. Errors would break the agent."""
    f: list[Finding] = []
    add = lambda sev, area, msg: f.append(Finding(sev, area, msg))  # noqa: E731

    # Referential integrity
    for rid, r in store.retailers.items():
        if rid not in store.preferences:
            add("error", "Retailer_Preferences", f"{rid} has no preference row")
        missing = [s for s in store.products if (r.distributor_id, s) not in store.inventory]
        if missing:
            add("error", "Distributor_Inventory",
                f"{rid}'s distributor {r.distributor_id} has no stock row for {missing}")
    for rows in store.history.values():
        for h in rows:
            if h.retailer_id not in store.retailers or h.sku_id not in store.products:
                add("error", "Purchase_History", f"{h.transaction_id} references unknown IDs")
    for p in store.products.values():
        if p.measure is None:
            add("error", "Product_Master", f"{p.sku_id} pack size {p.pack_size!r} is not parseable")

    # Do-not-call retailers
    dnc = sorted(rid for rid, p in store.preferences.items() if p.do_not_call)
    if dnc:
        names = ", ".join(f"{rid} ({store.retailers[rid].name})" for rid in dnc)
        add("warning", "Retailer_Preferences",
            f"{len(dnc)} retailers are flagged Do_Not_Call and must never be dialled: {names}")
    if "R001" in dnc:
        add("warning", "Challenge PDF",
            "R001 Sharma Traders, the retailer in the PDF's sample script, is Do_Not_Call. "
            "Use another Hindi retailer (for example R003 or R004) for demos.")

    # Duplicate names
    dup = {n: c for n, c in Counter(r.name for r in store.retailers.values()).items() if c > 1}
    if dup:
        add("warning", "Retailer_Master",
            f"{len(dup)} retailer names appear more than once; identify by Retailer_ID + city, "
            f"never by name alone (e.g. {', '.join(list(dup)[:4])})")

    # Language consistency
    for rid, p in store.preferences.items():
        if rid in store.retailers and store.retailers[rid].preferred_language != p.preferred_language:
            add("warning", "Retailer_Preferences",
                f"{rid} language differs between sheets ({store.retailers[rid].preferred_language} "
                f"vs {p.preferred_language})")

    # Inventory status consistency
    for i in store.inventory.values():
        if (i.available_units == 0) != (i.stock_status.lower() == "out of stock"):
            add("warning", "Distributor_Inventory",
                f"{i.distributor_id}/{i.sku_id}: {i.available_units} units but status {i.stock_status!r}")
    status = Counter(i.stock_status for i in store.inventory.values())
    add("info", "Distributor_Inventory",
        "Stock status counts: " + ", ".join(f"{k} {v}" for k, v in sorted(status.items())))

    # README claims vs reality
    claimed = store.readme.get("Records", "")
    m = re.search(r"(\d+)\s+test scenarios", claimed)
    if m and int(m.group(1)) != len(store.scenarios):
        add("warning", "Call_Scenarios",
            f"README says {m.group(1)} scenarios but the sheet has {len(store.scenarios)} "
            f"({store.scenarios[0].scenario_id}–{store.scenarios[-1].scenario_id})")
    m = re.search(r"(\d+)\s+distributor-SKU inventory rows", claimed)
    if m and int(m.group(1)) != len(store.inventory):
        add("info", "Distributor_Inventory",
            f"README says {m.group(1)} inventory rows but the sheet has {len(store.inventory)} "
            f"(every distributor has a row for every SKU)")

    # Units the data cannot convert
    units = sorted({p.selling_unit for p in store.products.values()})
    add("info", "Product_Master",
        f"Selling units: {', '.join(units)}. No box/case/carton conversion is supplied, so the "
        "agent must ask the retailer to restate box orders in selling units (CS07).")
    saffola_gold = [p.sku_id for p in store.products.values() if p.product_name == "Saffola Gold"]
    if len(saffola_gold) > 1:
        add("info", "README",
            f"Saffola Gold exists in {len(saffola_gold)} packs ({', '.join(saffola_gold)}). The README "
            "'Unit rule' says litres of Saffola Gold mean 1-litre packs (10 litres = 10 units).")

    # History shape and as-of date
    per = Counter(len(v) for v in store.history.values())
    add("info", "Purchase_History", "Rows per retailer: " +
        ", ".join(f"{n} rows × {c} retailers" for n, c in sorted(per.items())))
    no_hist = [rid for rid in store.retailers if rid not in store.history]
    if no_hist:
        add("warning", "Purchase_History", f"Retailers with no history: {no_hist}")
    add("info", "Snapshot", f"As-of date derived from Order_Date + Days_Since_Last_Order: "
        f"{store.as_of_date.isoformat()}")
    return f


def report_markdown(store: DataStore, findings: list[Finding]) -> str:
    lines = ["# Data quality report", "",
             f"Source: `{Path(store.source).name}`  ", f"As-of date: {store.as_of_date}  ",
             f"Counts: {len(store.retailers)} retailers, {len(store.products)} SKUs, "
             f"{sum(len(v) for v in store.history.values())} purchase rows, "
             f"{len(store.inventory)} inventory rows, {len(store.preferences)} preference rows, "
             f"{len(store.scenarios)} scenarios", ""]
    for sev in ("error", "warning", "info"):
        items = [x for x in findings if x.severity == sev]
        if items:
            lines += [f"## {sev.capitalize()}s ({len(items)})", ""]
            lines += [f"- **{x.area}:** {x.message}" for x in items]
            lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--workbook", default=None)
    parser.add_argument("--report", default=None, help="Also write the report to this Markdown file")
    args = parser.parse_args()
    store = load_workbook(args.workbook)
    db = build_sqlite(store)
    md = report_markdown(store, quality_report(store))
    print(f"SQLite written to {db}\n")
    print(md)
    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(md)


if __name__ == "__main__":
    main()
