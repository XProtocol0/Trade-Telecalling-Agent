# Data quality report

Source: `Marico_Synthetic_Data.xlsx`  
As-of date: 2026-11-20  
Counts: 100 retailers, 20 SKUs, 1000 purchase rows, 200 inventory rows, 100 preference rows, 19 scenarios

## Warnings (4)

- **Retailer_Preferences:** 3 retailers are flagged Do_Not_Call and must never be dialled: R001 (Sharma Traders), R025 (Ganesh Daily Needs), R082 (Patel Super Store)
- **Challenge PDF:** R001 Sharma Traders, the retailer in the PDF's sample script, is Do_Not_Call. Use another Hindi retailer (for example R003 or R004) for demos.
- **Retailer_Master:** 20 retailer names appear more than once; identify by Retailer_ID + city, never by name alone (e.g. Anand Traders, Balaji Traders, Patel General Store, Om Daily Needs)
- **Call_Scenarios:** README says 20 scenarios but the sheet has 19 (CS01–CS19)

## Infos (6)

- **Distributor_Inventory:** Stock status counts: Available 141, Low stock 43, Out of stock 16
- **Distributor_Inventory:** README says 100 inventory rows but the sheet has 200 (every distributor has a row for every SKU)
- **Product_Master:** Selling units: 1-litre pack, 5-litre pack, piece, sachet. No box/case/carton conversion is supplied, so the agent must ask the retailer to restate box orders in selling units (CS07).
- **README:** Saffola Gold exists in 2 packs (P006, P007). The README 'Unit rule' says litres of Saffola Gold mean 1-litre packs (10 litres = 10 units).
- **Purchase_History:** Rows per retailer: 10 rows × 100 retailers
- **Snapshot:** As-of date derived from Order_Date + Days_Since_Last_Order: 2026-11-20
