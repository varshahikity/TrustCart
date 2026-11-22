# TrustCart demo samples (verified results)

Everything here is synthetic: documents carry a "SYNTHETIC SAMPLE" banner and registration numbers start with DEMO-. The original sample files are unchanged; the folders `G_approved_sellers` and `H_manual_review_band` are new.

GST ownership scenarios (valid GST belonging to someone else, invalid GSTIN, employee registering a company and more) are in `GST_TEST_GUIDE.md`.

## Automatic decision rules

The application scores how well the documents match the registration form (average over six required values):

| Match | Decision |
|---|---|
| 75% to 100% | Approved automatically (the seller can sell straight away) |
| above 60% and below 75% | Sent to the administrator for manual verification |
| 60% or below | Rejected automatically (the seller can fix and resubmit) |

Safeguards: even at 75% or more, an inexact registration number, a different name on the ID, an expired document, a missing or unreadable required value, a failed document, or a warning (such as a duplicate file) sends the seller to the administrator instead.

## Part 1: seller documents (`documents/`)

Register each scenario at http://127.0.0.1:5000/seller/register with a new email each time. Upload in this order: Business Registration, Identity, Supporting.

| Field | Value |
|---|---|
| Full name | Rohit Sharma (Demo) |
| Business name | Sunrise Traders (Synthetic) |
| Phone | 9876543210 |
| Password | Demo@12345 |
| Business address | 21 Demo Market Road, Bengaluru, Karnataka 560002 |
| Business type | Sole proprietorship |
| Registration number | DEMO-REG-1001 |

| Folder | Files to upload | Match | Result produced by the application |
|---|---|---|---|
| A_approval_match | all 3 (slot 3 is a scanned PDF) | 100% | **Approved automatically** |
| H_manual_review_band | all 3 | about 69% | **Manual verification** by the administrator |
| B_mismatch | all 3 | about 57% | **Rejected automatically** (documents belong to a different business) |
| C_expired | file 1 from C, then files 2 and 3 from A | 100% | Manual verification: score is high but the certificate expired 31-Mar-2024 |
| D_unreadable | file 1 from D, then files 2 and 3 from A | 50% | **Rejected automatically**: the blurry file is unreadable. A clearer copy can be resubmitted |
| E_missing_field | file 1 from E, then files 2 and 3 from A | about 83% | Manual verification: no registration number on the certificate |
| F_invalid_files | any one file in any slot | n/a | Rejected at upload; no account is created |

### G_approved_sellers: three sample sellers with approved documents

These are the document sets of the three demo sellers. `seed-demo` attaches them and runs the real verification; each scores 100% and is approved automatically. Open the seller in the admin area to see the report. To re-test them yourself, use a fresh database (`reset-db`) and register with the values below. Registering them on top of the seeded sellers flags them as duplicates and sends them to manual verification, which is intended.

| Folder | Owner | Business | Address | Reg. no. | Type |
|---|---|---|---|---|---|
| seller1_demo_electronics | Demo Seller One | Demo Electronics (Synthetic) | 12 Sample Street, Bengaluru, Karnataka 560001 | DEMO-REG-0001 | Registered retailer |
| seller2_demo_home_books | Demo Seller Two | Demo Home & Books (Synthetic) | 34 Example Road, Mysuru, Karnataka 570001 | DEMO-REG-0002 | Registered retailer |
| seller3_demo_fashion_bags | Demo Seller Three | Demo Fashion & Bags (Synthetic) | 56 Test Avenue, Hubballi, Karnataka 580001 | DEMO-REG-0003 | Registered retailer |

Other things to try: as administrator, open an automatically rejected seller (B) and approve it (a written reason is required); resubmit as the seller after an automatic rejection with folder A's documents and watch it get approved; upload folder A's files for a second seller and see the duplicate warning.

The result is a screening aid. OCR and rules cannot prove a document is genuine or a business is legally registered.

## Part 2: QR codes (`qr/`)

Run `python -m flask --app app seed-qr-demo` first. It creates demo orders whose stored token hashes match these images. Sign in as **customer@demo.trustcart.local** and open **Verify Order** (`/verify`). The camera starts by itself; show it one of these images on another screen, or use **Upload a QR photo**. There is no paste option.

| File | Result (verified) |
|---|---|
| 1_valid_order_token.png | Code verified, order TC-DEMO-0001 (Wireless Mouse x1, Laptop Stand x1) |
| 2_second_valid_order_token.png | "belongs to a different account" for this customer. Sign in as customer2@demo.trustcart.local to see TC-DEMO-0002 |
| 3_cancelled_order_token.png | "no longer valid": cancelled order, revoked token |
| 4_unknown_token.png | "Code not recognised" |
| 5_wrong_website.png | Rejected: the code points to a different website, with a **Report this issue** button |
| 6_plain_text_not_a_url.png | Rejected: not a TrustCart code, with a **Report this issue** button |
| 7_package_label_with_valid_qr.png | Code verified (the QR is found inside a larger picture) |

Missed QR: upload any picture without a QR code (for example a document from `documents/`). The page says no QR was found and offers **Report this issue**. Reports go to the administrator under **QR problem reports**; the customer follows them under **My reports**.
