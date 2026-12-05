# GST ownership verification: sample scenarios

Everything here is synthetic. The GSTINs are structurally valid (correct state code, PAN pattern and check character) but are built from obviously fake PANs (ZZZ..0001Z) and cannot belong to a real business. The certificates carry a "SYNTHETIC SAMPLE" banner.

The GST result is **advisory**: it is shown to the administrator and the seller and never approves or rejects anyone. The document check (match percentage) and the GST check are separate.

## How to run a scenario

1. Register at `/seller/register` with the values below, uploading the three core documents from `documents/A_approval_match/` plus the scenario's `4_gst_certificate.png` in the **GST certificate** slot. Leave **Authorisation letter** empty unless the scenario says otherwise.
2. The seller's dashboard shows the GST result straight away (usually "Official check pending").
3. As administrator, open the seller (Seller verification), find **GST ownership verification**, and under **Official GST record** enter the values listed for the scenario. In real use you would look the GSTIN up on the official GST taxpayer search and enter what it shows.
4. Press **Save official record and re-check** and read the result.

Each scenario has its own GSTIN, so you can run several in one database. Re-using the same A documents for several sellers makes the *document* check show duplicate-file warnings; that is the duplicate check working and does not change the GST result.

## Form values (scenarios 1 to 7)

| Field | Value |
|---|---|
| Full name | Rohit Sharma (Demo) |
| Business name | Sunrise Traders (Synthetic) |
| Address | 21 Demo Market Road, Bengaluru, Karnataka 560002 |
| Business type | Sole proprietorship |
| Registration number | DEMO-REG-1001 |
| Your role | Owner, proprietor, partner or director |
| GSTIN | the one in the table below |

## Scenarios

| # | Folder | GSTIN to enter | Official record to enter | Result (verified) |
|---|---|---|---|---|
| 1 | `1_genuine_own_gst` | 29ZZZPZ0001Z1Z5 | Legal: Rohit Sharma (Demo). Trade: Sunrise Traders (Synthetic). Constitution: Proprietorship. Address: 21 Demo Market Road, Bengaluru, Karnataka 560002. Status: Active | Before the official record: **Official check pending**. After: **Ownership matched**, authority confirmed (the seller is the named proprietor) |
| 2 | `2_valid_gst_other_business` | 29YYYPY0002Y1ZB | Legal: Suresh Enterprises (Synthetic). Trade: Eastern Electronics (Synthetic). Constitution: Proprietorship. Address: 90 Other Road, Bengaluru, Karnataka 560001. Status: Active | **Identity mismatch** (already shown from the certificate alone): a valid GSTIN that belongs to a different business |
| 3 | `3_invalid_gstin` | 29ZZZPZ0003Z1ZQ | none needed | **Invalid GSTIN** immediately: the check character is wrong |
| 4 | `4_same_owner_different_trade_name` | 29ZZZPZ0004Z1Z2 | Legal: Rohit Sharma (Demo). Trade: Moonlight Mobiles (Synthetic). Constitution: Proprietorship. Address: as in 1. Status: Active | **Review required**: same owner, different shop name (a warning, not a rejection) |
| 5 | `5_wrong_address` | 29ZZZPZ0005Z1Z1 | Legal and trade as in 1. Address: 7 Lake View Road, Mysuru, Karnataka 570001. Status: Active | **Review required**: the registered address differs |
| 7 | `7_certificate_differs_from_official` | 29ZZZPZ0007Z1ZZ | Legal: Priya Nair (Demo). Trade: Eastern Traders (Synthetic). Constitution: Proprietorship. Address: as in 1. Status: Active | **Identity mismatch**: the certificate names a different legal name than the official record |

## Scenario 10: an employee registers a company

Use the five files in `10_employee_for_company/` (registration, identity, supporting document, GST certificate, authorisation letter).

| Field | Value |
|---|---|
| Full name | Punith Gowda (Demo) |
| Business name | Sunrise Traders Private Limited (Synthetic) |
| Address | 21 Demo Market Road, Bengaluru, Karnataka 560002 |
| Business type | Private limited company |
| Registration number | DEMO-REG-3010 |
| Your role | Employee managing the store |
| GSTIN | 29ZZZCZ0010Z1ZV |
| Uploads | files 1 to 3 in the three document slots, file 4 as GST certificate, file 5 as Authorisation letter |

Official record: Legal: Sunrise Traders Private Limited (Synthetic). Trade: Sunrise Traders (Synthetic). Constitution: Private Limited Company. Address: 21 Demo Market Road, Bengaluru, Karnataka 560002. Status: Active.

Result: **Authority to be confirmed**. The company identity matches, the authorisation letter names the seller and the company and is shown as evidence, but the administrator must still decide whether the letter is genuine. The document check for the same seller is a separate result (a 100% match and automatic approval).

## Scenario 9: the lookup service is unavailable

With `GST_PROVIDER=manual` (the default), **Look up through the GST API** is not offered. To see the failure path, set in `.env` a `GST_PROVIDER=api`, a `GST_API_URL` that cannot be reached, a `GST_API_KEY` and a `GST_API_FIELD_MAP`, restart, and press the button. The result is **Official check pending** with the message that this is not a sign the seller is fake, and the failure is audited.

## Not in this round

Scenario 6 (no online business presence) and scenario 8 (unauthorised brand dealership) belong to the internet-investigation and product-verification phases, which are not built yet.
