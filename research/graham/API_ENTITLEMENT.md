# EODHD API entitlement (measured, not assumed)

Probed by `research/graham/entitlement.py` in GitHub Actions. API calls made: 21. Key never logged.

| Probe | HTTP | Usable | What came back |
|---|---|---|---|
| user / plan | 200 | yes | dict keys=subscriptionType,paymentMethod,apiRequests,dailyRateLimit,apiRequestsDate,extraLimit / {"subscriptionType": "monthly", "paymentMethod": "Stripe", "apiRequests": 30, "dailyRateLimit": 100000, "apiRequestsDate": "2026-12-16", "extraLimit": 0} |
| EOD prices TSX (RY.TO) | 200 | yes | list[8115] first={"date": "1995-01-12", "open": 26.75, "high": 26.88, "low": 26.13, "close": 26.25, "adjusted_close": 2.1265, "volume": 3244400} |
| EOD prices US (AAPL.US) | 200 | yes | list[10572] first={"date": "1985-01-02", "open": 29.12, "high": 29.12, "low": 27.6192, "close": 27.888, "adjusted_close": 0.0951, "volume": 175302575} |
| EOD prices NSE (RELIANCE.NSE) | 404 | NO | text: Ticker Not Found. |
| EOD delisted US (LEHMQ.US) | 200 | yes | list[0] |
| EOD delisted TSX (NT.TO Nortel) | 404 | NO | text: Ticker Not Found. |
| Fundamentals TSX (RY.TO) | 200 | yes | dict keys=General,Highlights,Valuation,SharesStats,Technicals,SplitsDividends,Holders,InsiderTransactions,ESGScores,outstandingShares,Earnings,Financials / yearly BS 34 (1993-10-31..2026-10-31), quarterly BS 137 / has filing_date=True, fields: date,filing_date,currency_symbol,totalAssets,intangibleAssets,earningAssets,otherCurrentAssets,totalLiab,totalStockholderEquity,deferredLongTermLiab,otherCu |
| Fundamentals US (AAPL.US) | 200 | yes | dict keys=General,Highlights,Valuation,SharesStats,Technicals,SplitsDividends,AnalystRatings,Holders,InsiderTransactions,ESGScores,outstandingShares,Earnings,Financials / yearly BS 42 (1985-09-30..2026-09-30), quarterly BS 165 / has filing_date=True, fields: date,filing_date,currency_symbol,totalAssets,intangibleAssets,earningAssets,otherCurrentAssets,totalLiab,totalStockholderEquity,deferredLongT |
| Fundamentals NSE (RELIANCE.NSE) | 404 | NO | text: Symbol not found |
| Dividends (RY.TO) | 200 | yes | list[129] first={"date": "1995-01-19", "declarationDate": null, "recordDate": "1995-01-25", "paymentDate": "1995-02-24", "period": "Quarterly", "value": 0.0725, "unadjustedValu |
| Splits (SHOP.TO) | 200 | yes | list[1] first={"date": "2022-06-29", "split": "10.000000/1.000000"} |
| Earnings calendar | 200 | yes | dict keys=type,description,symbols,earnings |
| Symbol list TO incl delisted | 200 | yes | list[1723] first={"Code": "0P0001D8QF", "Name": "BMO Concentrated Global Equity Fund Adv Ser", "Country": "Canada", "Exchange": "TO", "Currency": "CAD", "Type": "FUND", "Isin":  |
| Symbol list US incl delisted | 200 | yes | list[60522] first={"Code": "0P0000V6X4", "Name": "Vanguard Target Retire Trust Plus 2040", "Country": "USA", "Exchange": "NYSE", "Currency": "USD", "Type": "FUND", "Isin": null} |
| Symbol list NSE | 404 | NO | text: Exchange Not Found. |
| Exchanges list | 200 | yes | list[70] first={"Name": "USA Stocks", "Code": "US", "OperatingMIC": "XNAS, XNYS, OTCM, XCBO", "Country": "USA", "Currency": "USD", "CountryISO2": "US", "CountryISO3": "USA"} |
| Bulk EOD TO one day | 200 | yes | list[1211] first={"code": "BXE", "exchange_short_name": "TO", "date": "2010-06-01", "open": 188.3999, "high": 188.3999, "low": 176.9999, "close": 180.5999, "adjusted_close": 108 |
| Bulk fundamentals TO | 403 | NO | text: Forbidden. Please contact support@eodhistoricaldata.com |
| Historical market cap (AAPL.US) | 200 | yes | dict keys=0,1,2,3,4,5,6,7,8,9,10,11,12,13,14 |
| Bond/rates: Canada 10y (CA10Y.GBOND) | 200 | yes | list[5293] first={"date": "2006-03-01", "open": 4.1289, "high": 4.157, "low": 4.116, "close": 4.1489, "adjusted_close": 4.1489, "volume": 0} |
| Bond ETF XBB.TO | 200 | yes | list[6586] first={"date": "2000-11-23", "open": 26.55, "high": 26.55, "low": 26.55, "close": 26.55, "adjusted_close": 9.9952, "volume": 4900} |
| SEC EDGAR companyfacts (AAPL) | 200 | yes | us-gaap concepts=512, entries carry 'filed' date |
