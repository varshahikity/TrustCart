# TrustCart

AI-assisted seller document verification with automatic approval by match percentage, administrator review, a 6-product demo catalogue, order-linked QR codes, camera-first customer QR verification, mismatch reports and QR problem reports. Flask + SQLite.

Everything in this README was run and checked, except the items listed under **Not verified** at the end.

## 1. Setup on Windows (PowerShell, inside the TrustCart folder)

Use **Python 3.12**. The bundled OCR engine does not support 3.13 yet. Do not use plain `python -m venv`, which may pick an old Python.

```powershell
py -3.12 -m venv venv
venv\Scripts\Activate.ps1
python --version                      # must say 3.12.x
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
copy .env.example .env
```

If PowerShell blocks activation: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

### OCR engines
- **RapidOCR (default).** Installed by `requirements.txt`. The models are bundled, so there is nothing else to install and no internet is needed after `pip install`.
- **Tesseract (optional).** Install the Tesseract program for Windows (the UB Mannheim installer is the usual one), then `python -m pip install pytesseract` and set in `.env`:
  `OCR_ENGINE=tesseract` and `TESSERACT_CMD=C:\Program Files\Tesseract-OCR\tesseract.exe`.
- PDFs with real text are read directly. Scanned PDFs are turned into pictures (pypdfium2, no extra install) and then OCR'd.
- QR images are decoded on the server with OpenCV, which `requirements.txt` installs.

### Database
```powershell
python -m flask --app app init-db         # new database
python -m flask --app app seed-demo       # 4 sellers (3 verified automatically from sample documents), 2 customers, 6 products; safe to repeat
python -m flask --app app seed-qr-demo    # 3 demo orders that match the sample QR images (safe to repeat)
python -m flask --app app create-admin    # asks for name, email, password (hidden)
python -m flask --app app run --debug
```
Open http://127.0.0.1:5000. Admin sign-in: http://127.0.0.1:5000/admin/login. There is no public admin registration.

**Upgrading an existing database.** The schema is now version 4. `init-db` upgrades a version 3 database in place and keeps all your data. Then run `python -m flask --app app seed-demo` once: it removes the 14 old sample products (`prune-demo-products` does only that) and keeps the 6 that remain. Your existing demo sellers keep their status but will not have sample documents on file; if you want the three sellers verified from documents, run `python -m flask --app app reset-db` instead (it backs up your old file to `instance\backups\` first and does not touch uploads), then the seed commands and `create-admin`. A version 2 database always needs `reset-db`.

## 2. Configuration (`.env`)

| Setting | Meaning |
|---|---|
| `SECRET_KEY` | Signs sessions. Set a long random value for anything beyond a local demo. |
| `BRAND_NAME` | Site name shown everywhere. |
| `APP_BASE_URL` | Written into every QR code. Must be the address customers open. Default `http://127.0.0.1:5000`. |
| `AUTO_APPROVE_MIN_PERCENT` | Match percentage at or above which a seller is approved automatically. Default `75`. |
| `AUTO_REJECT_MAX_PERCENT` | Match percentage at or below which a seller is rejected automatically. Default `60`. |
| `OCR_ENGINE`, `TESSERACT_CMD` | See OCR engines above. |
| `SESSION_COOKIE_SECURE` | Set to `1` when serving over HTTPS. |

**Local demo vs production.** The demo uses the built-in Flask server, a SQLite file, the shared demo password and an in-memory rate limiter. For a real deployment you would use a production server behind HTTPS, a strong `SECRET_KEY`, `SESSION_COOKIE_SECURE=1`, a real database and file storage, no demo accounts, and a shared rate-limit store. This project is not hardened for that as delivered.

## 3. Demo accounts (synthetic)

Password for every demo account: `Demo@12345`

| Role | Email | Notes |
|---|---|---|
| Customer | customer@demo.trustcart.local | owns demo order TC-DEMO-0001 |
| Customer | customer2@demo.trustcart.local | owns demo order TC-DEMO-0002 |
| Seller (approved, documents verified) | seller1@demo.trustcart.local | Demo Electronics: Wireless Mouse, Laptop Stand |
| Seller (approved, documents verified) | seller2@demo.trustcart.local | Demo Home & Books: Ceramic Coffee Mug, Ruled Notebook Set |
| Seller (approved, documents verified) | seller3@demo.trustcart.local | Demo Fashion & Bags: Cotton T-Shirt, Leather Wallet |
| Seller (pending) | seller4@demo.trustcart.local | has no documents; for the application-status view |
| Admin | the one you create with `create-admin` | |

## 4. Sample products and the three approved sample sellers

`seed-demo` creates **6 sample products, one per category** (Wireless Mouse, Laptop Stand, Ceramic Coffee Mug, Ruled Notebook Set, Cotton T-Shirt, Leather Wallet), each with a local SVG placeholder image (an illustration, not a photograph). The 14 products that earlier versions created are removed by `seed-demo` (or by `prune-demo-products` alone), and only demo-seller products are touched. Re-running adds nothing.

The three demo sellers (`seller1`, `seller2`, `seller3`) are not approved by a shortcut. The seed attaches their sample documents (`demo_samples/documents/G_approved_sellers/`) and runs the real OCR verification. Each scores **100%** and is approved automatically, so the admin can open any of them and see the extracted text, field-by-field report and run history. If the sample files or an OCR engine are missing, the seed says so and approves them directly instead.

## 5. Seller verification: automatic decision by match percentage

The overall **match percentage** is the average, over six required values, of how well each agrees with the registration form: business name, registration number and address on the registration document; owner name and an ID number on the identity document; business name on the supporting document. A match counts 100%, a near-miss counts its similarity, a wrong registration number counts 0% (an identifier is right or wrong), and a missing or unreadable value counts 0%.

| Match | Decision |
|---|---|
| **75% to 100%** | **Approved automatically.** The seller can sell straight away. |
| **above 60% and below 75%** | **Manual verification.** The administrator is notified and decides. |
| **60% or below** | **Rejected automatically.** The seller sees the score and can correct and resubmit. |

Safeguards (my addition, because a high score alone can hide a serious problem). Even at 75% or more, the seller goes to the administrator instead of being approved automatically if: the registration number does not match exactly, the name on the identity document does not match the owner, a document is expired, a required value is missing or unreadable, a document could not be processed, or there is a warning such as a duplicate file or low OCR confidence. These never lower a seller into a rejection; only the percentage does. You can change the two percentages in `.env`; the safeguards are in `decide()` in `services/seller_verification.py`.

Because an automatic rejection can be caused by a blurry photo, a seller rejected **automatically** can update their details, replace documents and resubmit. A seller rejected **by an administrator** cannot. An administrator can still override any automatic decision (approving an automatic rejection or a non-matching result needs a written reason, which is audited) and can suspend an automatically approved seller.

### Sample documents (`demo_samples/documents/`) and what the application produces

Register at `/seller/register` (new email each time) with: name `Rohit Sharma (Demo)`, business `Sunrise Traders (Synthetic)`, address `21 Demo Market Road, Bengaluru, Karnataka 560002`, type `Sole proprietorship`, registration number `DEMO-REG-1001`. Upload the three files in the order registration, identity, supporting. Full guide: `demo_samples/TEST_GUIDE.md`.

| Folder | Match | Result (verified) |
|---|---|---|
| A_approval_match | 100% | **Approved automatically** |
| H_manual_review_band | about 69% | **Manual verification** by the administrator |
| B_mismatch | about 57% | **Rejected automatically** (different business) |
| C_expired | 100% | Manual verification: score is high but the certificate is expired |
| D_unreadable (file 1; files 2 and 3 from A) | 50% | **Rejected automatically** (blurry file read as unreadable); resubmittable |
| E_missing_field (file 1; files 2 and 3 from A) | about 83% | Manual verification: no registration number on the certificate |
| F_invalid_files | n/a | Rejected at upload; no account is created; the rejection is logged |
| G_approved_sellers (three sets) | 100% each | Already used by the seed for the three demo sellers |

If you register G's documents again as a new seller they are flagged as duplicates of the seeded sellers and go to manual verification; use folder A for a fresh automatic approval.

The checks are OCR plus fixed rules. They find missing, mismatched and expired values and repeated files. They cannot prove a document is genuine or that a business is legally registered, and no government service is called.

Status lifecycle: `Pending → Processing → Approved / Review required / Rejected` (plus `Corrections requested`, `Suspended`). Processing runs in a background thread and the seller dashboard refreshes by itself. A crashed run returns to a retryable state; an administrator can **Re-run verification**; two runs can never overlap.

## 5a. GST ownership verification (advisory)

TrustCart asks a harder question than "does the document match the form?": **is this person really connected to the business this GSTIN belongs to?** Someone could upload another company's genuine certificate and number.

**Registration form additions.** GSTIN (optional; only GST-registered businesses have one), the seller's role (owner, proprietor, partner or director / authorised representative / employee), a **GST certificate** upload (required when a GSTIN is given) and an **authorisation letter** upload (required when the seller is not the owner). The business types now include LLP.

**Phase 1: the number.** Format, state code, the embedded PAN, the check character (verified against two widely published sample GSTINs), whether the PAN's taxpayer type fits the declared business type (an individual PAN for a sole proprietorship, a company PAN for a private limited company), whether the state in the address agrees with the GSTIN, and whether another TrustCart seller already uses the number. A valid-looking GSTIN is not proof of an active registration or of ownership, and the page says so.

**Official record.** The administrator opens the official GST taxpayer search (link on the page), looks the GSTIN up, and **enters what it shows**. TrustCart does not automate that portal or try to get past its CAPTCHA. Optionally, `GST_PROVIDER=api` adds a **Look up through the GST API** button for a provider you hold a key for; set `GST_API_URL` (with `{gstin}` in it), `GST_API_KEY`, and a `GST_API_FIELD_MAP` that says where the legal name, trade name, status and so on are in the provider's JSON (see `.env.example`). The adapter was exercised only against a local test server, not any real provider. The source, time and person are stored with every record.

**Phase 2: ownership matching, entity-aware.** A sole proprietor's legal name is a person (compared with the seller) and the trade name is the shop. A partnership, LLP or company's legal name is the entity ("Pvt Ltd" and similar words are ignored when comparing with the shop name). Names ignore word order and initials. The certificate is compared with the form and with the official record, so an altered certificate or someone else's certificate shows up. **Authority:** a proprietor-owner whose name matches the GST legal name is confirmed; an owner claim for a partnership or company cannot be confirmed from GST data (it lists no partners or directors); a representative or employee needs an authorisation letter, which is read and shown as evidence but must still be confirmed by a person.

**Results:** Ownership matched · Authority to be confirmed · Review required (trade name or address differs, certificate unreadable and so on) · Identity mismatch · Invalid GSTIN · GST registration not active · GSTIN used by another seller · **Official check pending** (nothing checked yet, or the lookup failed; never treated as a negative finding) · No GSTIN given.

**It is advisory.** As you chose, these findings are shown to the administrator (a GST card on the seller page, a GST column in the list, two dashboard counts) and to the seller, and they never change the automatic approval described in section 5. If the GST engine itself fails, the document decision still stands and the GST status shows "Check failed".

Scenarios and the exact values to enter are in `demo_samples/GST_TEST_GUIDE.md`: genuine seller (1), valid GST of another business (2), invalid GSTIN (3), same owner with a different shop name (4), wrong address (5), certificate that disagrees with the official record (7), lookup unavailable (9) and an employee registering a company (10). Scenarios 6 and 8 (web presence, brand dealership) belong to later phases that are not built.

Upgrading: `python -m flask --app app init-db` upgrades a version 3 or 4 database to version 5 in place and keeps your data. Existing sellers have no role or GSTIN; a seller who resubmits is asked for them.

## 6. Complete demo: order → packing → QR → verification → report

1. Sign in as **customer@demo.trustcart.local**. Browse `/products/`, open the Wireless Mouse and a Ceramic Coffee Mug, add both to the cart (Add to Cart), open **Cart**, then **Checkout**. Enter a delivery address and place the order (cash on delivery, demo). Two orders are created, one per seller. Note the order IDs (`TC-YYYYMMDD-XXXXXX`).
2. Sign in as **seller1@demo.trustcart.local** → **Orders & Packing** → open the mouse order. Click **Confirm order**, then **Start packing**, tick each item as **Packed**, then **Complete packing & create QR**. You land on the printable **package label** with the QR code.
3. Download or print the label (Print label button). The QR contains `APP_BASE_URL/verify/<random token>` and no customer data.
4. Sign in as the customer. Open **Verify Order**. The camera starts by itself (allow it when the browser asks); hold the label in front of it. Or **upload a QR photo** (the PNG the seller sees works). There is no paste option. You see the order reference, products and quantities, the approved seller, packing status and time, and a note saying what this check does not prove.
5. Click **It matches: confirm received** (order becomes Delivered), or use a separate order and click **Report a mismatch**: choose a category, describe the problem, attach up to 3 JPG/PNG photos. You get a reference such as `MR-00001`.
6. Sign in as the administrator. **Orders** → the order → status history, QR status and verification events. **QR events** lists every scan, rejection and confirmation. **Mismatch reports** → open the report → view the evidence → **Start review** → record the investigation result → **Resolve** or **Dismiss**. The customer gets a notification and sees the result under **My reports**.

### Ready-made sample QR codes
After `seed-qr-demo`, sign in as **customer@demo.trustcart.local** and verify each image in `demo_samples/qr/` (upload it at `/verify`, or show it to the camera on another screen):

| File | Result (verified) |
|---|---|
| 1_valid_order_token.png | Code verified, order TC-DEMO-0001 |
| 2_second_valid_order_token.png | "belongs to a different account" for this customer. Sign in as customer2 to see TC-DEMO-0002 |
| 3_cancelled_order_token.png | "no longer valid" (cancelled order, revoked token) |
| 4_unknown_token.png | "Code not recognised" |
| 5_wrong_website.png | rejected: points to a different website |
| 6_plain_text_not_a_url.png | rejected: not a TrustCart code |
| 7_package_label_with_valid_qr.png | Code verified (QR found inside a larger picture) |

These sample codes point at `http://127.0.0.1:5000`. If you change `APP_BASE_URL`, they are still read by their token, but a code whose address has a different host is rejected by design.

## 6a. Camera scanning, troubleshooting and wrong or missing QR codes

The scanner library (jsQR) is bundled in `app/static/js/`, so nothing loads from the internet. Browsers that have the built-in `BarcodeDetector` use it; the others use jsQR. The page explains each failure:

| Message | What to do |
|---|---|
| "Camera access was blocked" | Click the camera or lock icon in the address bar, set Camera to Allow, press Start camera. On Windows also check Settings → Privacy & security → Camera. |
| "The camera needs a secure page" | Open the site as `http://localhost:5000` or `http://127.0.0.1:5000`. Browsers refuse the camera on a plain network address such as `http://192.168.x.x`. |
| "The camera is busy" | Close other apps or tabs using the camera (video calls). |
| "No camera was found" | Use **Upload a QR photo**. |

Using a phone on the same Wi-Fi needs HTTPS: `python -m pip install cryptography`, run `python -m flask --app app run --host 0.0.0.0 --cert=adhoc`, open `https://<your-computer-ip>:5000` (accept the browser's certificate warning), and set `APP_BASE_URL=https://<your-computer-ip>:5000` in `.env` so new QR codes use that address. The ready-made sample QR images always point at `127.0.0.1:5000`.

**Wrong, missing or misleading QR codes.** When a scan fails (no QR found in the photo, a code for another website, a code that is not a TrustCart link, an unknown code, a code that belongs to someone else's order, a cancelled order), the page explains why and shows **Report this issue** with the problem type already chosen. Customers can also open **Report a wrong or misleading QR code** from the scan page at any time. The form takes a problem type, a description, an optional order reference (only the customer's own orders) and an optional photo. The customer gets a reference such as `QI-00001` and can follow it under **My reports**. Administrators see them under **QR problem reports** (list, photo, status, finding), the dashboard counts them, resolving needs a recorded finding, and the customer is notified. After a failed scan the camera stays off until the user presses Start camera, so it cannot loop on a bad code.

## 7. Automated tests
```powershell
python -m pytest
```
**Result of the last run in this build environment (Linux, Python 3.12): 163 passed, 0 failed, about 135 seconds.** The tests include the GSTIN checks, every GST scenario above (on real OCR of the sample certificates), the API adapter against a local test server, advisory-only behaviour and failure isolation, and a regression test that decodes 300 freshly generated QR codes. They use the real sample documents with real OCR and the real sample QR images. They cover: the three decision bands and their exact boundaries (75.0, 74.9, 60.1, 60.0), configurable thresholds, every safeguard, automatic approval, manual review and automatic rejection on real documents, resubmission after an automatic rejection, the three seeded sellers, the removal of the 14 products and the in-place schema upgrade, the scan page (camera-first, no paste option, bundled scanner, camera permission header, no restart loop), QR problem reports end to end with access control, registration and login rules, duplicate email, wrong credentials, role restrictions for all three roles, CSRF, rate limiting, unsafe uploads, private documents and path traversal, scenarios A to F plus a corrupted PDF, duplicate files, status transitions and audit entries, override justification, resubmission history, retry after a crash and run overlap, cart and stock rules, one order per seller, double-submit protection, rollback on a stock change, order privacy between customers, cancellation and restocking, packing rules, a single QR per order under repeated clicks, hashed tokens, the configured QR address, other-seller access, QR scanning for every sample image, wrong customer, revoked, unknown and malformed tokens, confirmation once, mismatch reports with evidence and access control, admin dashboard numbers against the database, product search, filtering and disabling, and seller product ownership.

Separately checked by hand against a running app: background verification (status moved Processing → Review required by itself), real CSRF tokens in every tested form, and all five CLI commands on a clean database, including refusal and backup of an old database. The optional Tesseract engine produced the same outcome for scenarios A to E.

## 8. Security summary
Password hashing; CSRF on every state-changing form; server-side role checks on every protected route; parameterised SQL; uploads accepted only as PDF, PNG or JPG, checked by extension, size and file signature, stored under random names, never served from a user-supplied path; seller documents and QR images served only to the authorised roles; QR tokens are 192-bit random values, only their SHA-256 hash is stored, they can be revoked, and the same token is never reissued; stock changes and order creation happen in one transaction; audit log for administrator actions; in-memory rate limits on login, registration, checkout, scanning and uploads; no secrets in the repository.

## 9. Remaining limitations
- Verification is OCR plus rules. It cannot detect a skilfully edited document, and no real registration database is queried.
- The rules expect labelled fields such as "Business Name", "Registration No." and "Valid Until". Differently laid-out real documents would need new label patterns.
- OCR on the sample documents is reliable; on phone photos of real papers it will be less so. Low-confidence and unreadable results are sent to the administrator, never passed.
- Background processing uses a thread inside the web process, which suits a demo. It is not a job queue.
- Rate limiting is per process and in memory. SQLite and local file storage are for the demo.
- Checkout is simulated cash on delivery. No payments, shipping or tax.
- Product photos are generated placeholders unless a seller uploads one.
- A QR code ties a package to its recorded order. It does not prove the product inside is genuine or that the package was not opened.
- Camera scanning needs a secure context (localhost or HTTPS). If it cannot start, the page says why and the image upload still works.
- Customer notifications are in-site only (no email or SMS).
- QR reading from an uploaded photo uses OpenCV. It was made more robust (the default detector missed about 1 in 200 clean codes), but a very poor photo can still fail, which is why reporting a problem is offered.
- Automatic approval trusts OCR and rules. A skilfully forged document with consistent details would be approved. The administrator can review and suspend any seller at any time, and the safeguards send the riskiest cases to a human, but this is a screening aid, not proof.

## 10. Not verified
- **GST:** no live GST portal or GST API was contacted (my environment has no internet and I have no key). The official record is entered by hand, and the API adapter was tested only against a local test server with an assumed response layout. The GST state-code list and PAN taxpayer types are from my knowledge of the published scheme, and the check-character algorithm was confirmed only against two published sample GSTINs. Certificate reading expects the labels of the standard registration certificate (Registration Number, Legal Name, Trade Name, Constitution of Business, Address of Principal Place of Business).
- **Camera scanning was tested in a real browser, but not on real hardware.** I ran the scan page in headless Chromium 131 on Linux with a simulated webcam showing each sample QR code: a valid code opened the verified order by itself, a QR for another website and a plain-text QR each produced one rejection with a Report button and left the camera off, a blank scene did not produce a false match, and "no camera" and "opened by a network address" showed the right instructions. It was not tried on Windows, on a phone, on Edge or Firefox, with a real webcam, or with the real browser permission prompt (headless Chromium reports a denied camera with a different error name, so that message is written from the browser specification, not observed).
- I did not run the application on Windows, only on Linux with Python 3.12.
- I did not review the pages visually, so the layout, and the print stylesheet for the package label, are untested by eye.
- Tesseract was tested on Linux only.

## 11. Layout
`app/` blueprints (auth, customers, sellers, orders, verification, admin, products, main), templates and static files (including the bundled `jsQR.js`, Apache-2.0) · `services/` OCR, document fields, seller verification, QR, order workflow, notifications · `database/` schema, seed data, placeholder generator · `demo_samples/` supplied sample documents and QR images, plus the new G and H document sets · `tests/` · `FILES_CHANGED.md` lists every modified and new file and the schema changes.
