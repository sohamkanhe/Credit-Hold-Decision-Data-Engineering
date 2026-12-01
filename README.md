# Case B - Put India and UK customers on credit hold?

## 1. The Situation

Message from the Global Credit & Collections Leader:

> "Our DSO has blown out. It was around 65 days in February and it's over 72 now. When I look at the aging, India and UK look terrible, with huge amounts showing as long overdue. I want to put all India and UK customers on credit hold from Monday until they clear their overdue balances. Data Engineering, please confirm the numbers by Friday so the credit team can send the letters."

## 2. Your role and your task

You are a Data Engineer in the Finance Data Engineering team. You have 9 months of data (Oct 2025 to Jun 2026): the invoices (bills) we sent to customers, and the payments we received from them. The data comes from 10 group companies in three regions: Americas, EMEA (Europe, Middle East and Africa) and APAC (Asia-Pacific). Each company records amounts in its own currency (for example INR, GBP, USD).

Your job:

1. Build a repeatable pipeline that reads and cleans the raw data, then loads it into clean tables.
2. Calculate DSO for each month from Jan to Jun 2026 (terms in section 3, formula in section 4).
3. Build an AR aging report by customer country as of 30-Jun-2026. Show unpaid amounts in USD by aging bucket and the percentage past due (see section 4).
4. Tell the Collections Leader whether the claims in the message are correct and whether the credit hold should go ahead. If not, explain what is actually happening and what they should do instead.

## 3. Key terms (read these first)

| Term | What it means |
| --- | --- |
| Invoice | A bill we send to a customer for goods or services. The customer must pay it by its due date. In ar_invoices file: doc_type = INV, positive amount. |
| Credit note | A document we send to a customer to reduce what they owe, for example after a price correction or returned goods. In ar_invoices file: doc_type = CN, stored as a negative amount. |
| Due date | The last date by which the customer must pay. It is the invoice date plus the customer's payment terms (NT30 = 30 days, NT60 = 60 days, and so on). |
| Past due (overdue) | An invoice that is still not fully paid after its due date. Days past due = 30-Jun-2026 minus the due date. |
| Cash receipt | A payment we received from a customer (cash_receipts tab). A customer can pay one invoice in several parts. |
| Applied cash | A receipt that has been matched to an invoice (applied_invoice_no is filled in). It reduces what is still owed on that invoice. |
| Unapplied cash | A receipt that has not been matched to any invoice yet (applied_invoice_no is blank). Do not subtract it from Open AR; report its total separately. |
| AR (Accounts Receivable) | Money customers owe us for invoices we have sent but they have not yet paid. |
| Open AR | The total amount still unpaid on a given date. Formula A in section 4. |
| Sales | The value we invoiced in a period: invoices minus credit notes. |
| DSO (Days Sales Outstanding) | Roughly how many days, on average, it takes us to collect money after we bill a customer. A higher DSO means customers are paying more slowly. Formula B in section 4. |
| AR aging | A report that groups the unpaid amount by how late it is: not yet due, 1-30 days late, 31-60, 61-90, over 90. Formula C in section 4. |
| Credit hold | Stopping further sales on credit to a customer until they pay what they owe. |
| Region | Americas, EMEA or APAC. For this case, use the region of the company that sent the invoice, from the company_codes tab. |
| FX rate | Exchange rate used to convert a local currency into US dollars (fx_rates tab). Formula D in section 4. |

## 4. How to calculate

### A. Open AR at a month-end

**Open AR = (all invoices and credit notes dated on or before month-end) - (applied cash received on or before month-end)**

Credit notes are negative, so they lower Open AR automatically. Do not subtract unapplied cash.

### B. DSO for month M (calculate it for each month, Jan to Jun 2026)

**DSO(M) = [Open AR at end of M / Sales in M and the two months before] x number of calendar days in those 3 months**

For Example (made-up numbers, not from this data): Open AR at 31-Mar = USD 2 million . Sales in Jan + Feb + Mar = USD 3 million. Days = 31 + 28 + 31 = 90. DSO = 2 / 3 x 90 = 60 days.

### C. AR aging at 30-Jun-2026

**Unpaid amount of an invoice = invoice amount - applied cash received on or before 30-Jun-2026**

**Days past due = 30-Jun-2026 - due date**

**% past due = unpaid amount in the 1-30, 31-60, 61-90 and 90+ buckets / total unpaid amount x 100**

Buckets: Current (0 days or less, not yet due), 1-30, 31-60, 61-90, 90+ days past due. Show the totals in USD by country.

Worked example: an invoice due on 15-May-2026 with USD 500 still unpaid is 46 days past due on 30-Jun-2026, so USD 500 goes into the 31-60 bucket.

### D. Converting to US dollars

**USD amount = local amount x avg_rate (from fx_rates, for the month of the invoice date)**

Use the same invoice-month rate for the cash applied to that invoice, so a fully paid invoice comes to exactly zero. Convert unapplied cash at the rate for the month it was received.

Worked example: a EUR 1,000 invoice dated in March, with a March EUR rate of 1.08, is USD 1,080.

## 5. The Data

File Name | What one row is | Columns
--- | --- | ---
ar_invoices | One invoice or credit note we sent to a customer (3,450 rows) | invoice_no, company_code, customer_id, invoice_date, due_date, currency, invoice_amount, doc_type, sales_order
cash_receipts | One payment received from a customer (2,700 rows) | receipt_id, company_code, customer_id, receipt_date, amount_received, currency, applied_invoice_no, bank_ref
customer_master | One customer (134 rows) | customer_id, customer_name, country, region, customer_segment, payment_terms, credit_limit_usd, status
company_codes | One group company (10 rows) | company_code, entity_name, country, local_currency, segment, region, source_erp
fx_rates | One exchange rate for one currency in one month (72 rows) | rate_month, from_currency, to_currency, avg_rate

### Getting started

- The source data files are in the `input_data/` folder.
- `Data_Dictionary_Case_B.xlsx` explains the columns and provides examples.
- Use `submission_yourname_caseb/` as the sample submission format. It includes `Results.xlsx` and a `code/` folder.
- You can fork this repository or download the files and folders you need. Make sure your working copy includes the source data, data dictionary, and sample submission folder.

## 6. Before you start

- The data comes straight from the source systems and has NOT been cleaned. Expect problems. Finding them, deciding what to do with each one, and explaining why is a big part of this task.
- Dates and amounts are stored as text, exactly as they were exported. Not every company uses the same date format, so check before you convert.
- The data dictionary excel file explains every column, with an example value.
- Do not edit the data files manually. Perform all data cleaning and transformation steps in code to ensure they are reproducible.
- If anything is unclear, make a reasonable assumption, note it in your submission workbook, and continue. We assess your reasoning, not whether your assumption is correct.

## 7. What to submit

1. **Recommendation:** A short response to the Collections Leader. State your decision within the first three lines: go, no-go, or proceed with a changed plan. Use up to five key numbers to support your recommendation. Keep the entire response concise enough to fit on one screen.
2. **Data quality findings:** a list of the data problems you found. For each one, say how many rows (or how much money) it affects and what you did: fix it, flag it, or reject it. Never delete rows without recording it.
3. **Pipeline code (ETL = Extract, Transform, Load):** SQL and/or Python that reads the raw data, cleans it, and loads clean tables. It must run from start to end with one command and produce every number in your recommendation. Show how many rows went in, how many were loaded and how many were rejected.
4. **KPIs and chart:** DSO by month (Jan to Jun 2026) and AR aging by country at 30-Jun-2026 (in USD, with % past due). Put each chart or table in its own tab and write a one-line description of it in cell B2 of that tab.

## 8. How to submit

1. Download the `submission_yourname_caseb` folder and use it as your template. Replace `yourname` with your name.
2. Complete `Results.xlsx`, including the `Submission` and `AI Declaration` tab, and put your code in the `code/` folder.
3. Zip the completed folder as `YourName_CaseB.zip`.
4. Email the ZIP as instructed.

## 9. Using AI tools (you must tell us)

You may use AI tools such as ChatGPT, Claude, Copilot or Gemini. We use them at work too. Using AI will not cost you marks; hiding it will.

If you used AI, fill in the AI Declaration tab in `Results.xlsx`:

- which tool(s) you used, and for what
- 2-3 of your key prompts
- how you checked the AI's output (row counts, totals, spot checks)
- what benefit you got
- what worked well
- what did not work well, and at least one place where you disagreed with or corrected the AI

You must be able to explain every line of code you submit. In the interview we may ask you to change a rule live.

This is mock data, so it is safe to use in prompts. In a real job, never paste confidential company data into public AI tools.

---

All company, vendor, customer and amount data in this workbook is fictitious and created for assessment only.
