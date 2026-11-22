# Files changed in this update

Compared with the previously delivered package.

**New: GST ownership verification, phases 1 and 2 (advisory).**
- `services/gstin.py` GSTIN format, state code, embedded PAN, check character, PAN type versus business type
- `services/gst_fields.py` reads a GST registration certificate
- `services/gst_provider.py` API adapter (configurable, for a key you obtain) with safe failure handling
- `services/gst_ownership.py` entity-aware ownership matching and authority assessment, plus the database layer
- admin: official record entry, API lookup, re-check, GST card on the seller page, dashboard counts
- seller: GSTIN, role, GST certificate and authorisation letter on registration and resubmission; GST result on the dashboard
- `demo_samples/documents/I_gst_ownership/` and `demo_samples/GST_TEST_GUIDE.md`

**Fix: QR reading from a photo.** `services/qr_service.py` now tries several detectors and image variants. OpenCV's default detector missed about 1 in 200 clean codes, which also made two tests fail intermittently.

## Modified (23)

- `.env.example`
- `README.md`
- `app/admin/routes.py`
- `app/db.py`
- `app/sellers/routes.py`
- `app/static/css/style.css`
- `app/templates/admin/dashboard.html`
- `app/templates/admin/seller_review.html`
- `app/templates/admin/sellers.html`
- `app/templates/partials/macros.html`
- `app/templates/sellers/dashboard.html`
- `app/templates/sellers/register.html`
- `app/templates/sellers/resubmit.html`
- `config.py`
- `database/schema.sql`
- `demo_samples/TEST_GUIDE.md`
- `services/document_fields.py`
- `services/qr_service.py`
- `services/seller_verification.py`
- `tests/conftest.py`
- `tests/test_public_and_seed.py`
- `tests/test_scan_page_and_qr_issues.py`
- `tests/test_seller_verification.py`

## New (18)

- `app/templates/partials/gst_report.html`
- `demo_samples/GST_TEST_GUIDE.md`
- `demo_samples/documents/I_gst_ownership/10_employee_for_company/1_business_registration.png`
- `demo_samples/documents/I_gst_ownership/10_employee_for_company/2_identity.png`
- `demo_samples/documents/I_gst_ownership/10_employee_for_company/3_supporting_tax.png`
- `demo_samples/documents/I_gst_ownership/10_employee_for_company/4_gst_certificate.png`
- `demo_samples/documents/I_gst_ownership/10_employee_for_company/5_authorization_letter.png`
- `demo_samples/documents/I_gst_ownership/1_genuine_own_gst/4_gst_certificate.png`
- `demo_samples/documents/I_gst_ownership/2_valid_gst_other_business/4_gst_certificate.png`
- `demo_samples/documents/I_gst_ownership/3_invalid_gstin/4_gst_certificate.png`
- `demo_samples/documents/I_gst_ownership/4_same_owner_different_trade_name/4_gst_certificate.png`
- `demo_samples/documents/I_gst_ownership/5_wrong_address/4_gst_certificate.png`
- `demo_samples/documents/I_gst_ownership/7_certificate_differs_from_official/4_gst_certificate.png`
- `services/gst_fields.py`
- `services/gst_ownership.py`
- `services/gst_provider.py`
- `services/gstin.py`
- `tests/test_gst.py`

## Removed (0)



## Schema (version 4 to 5, upgraded in place without losing data)

- `seller_profiles.gstin`, `seller_profiles.seller_role`, `seller_profiles.gst_status`
- New table `gst_official_records` (the official record, with source, link, time and who entered it)
- New table `gst_checks` (every GST evaluation with its full report, kept as history)

Run `python -m flask --app app init-db` to upgrade a version 3 or 4 database.
