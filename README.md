# TrustCart-AI

**AI-Assisted Seller Authentication & QR-Based Order Verification E-Commerce Platform**

[![Python 3.12](https://img.shields.io/badge/Python-3.12.10-1D4ED8?style=flat-square&logo=python&logoColor=white)](.python-version)
[![Flask 3](https://img.shields.io/badge/Flask-3.x-0F294A?style=flat-square&logo=flask&logoColor=white)](requirements.txt)
[![PostgreSQL & SQLite](https://img.shields.io/badge/Database-PostgreSQL%20%7C%20SQLite-059669?style=flat-square)](database/schema_pg.sql)
[![OCR RapidOCR](https://img.shields.io/badge/OCR-RapidOCR%20%2B%20PyPDFium2-F59E0B?style=flat-square)](services/ocr_service.py)
[![Deploy to Render](https://img.shields.io/badge/Deploy-Render%20Blueprint-1D4ED8?style=flat-square)](render.yaml)

TrustCart-AI is a full-stack Flask marketplace built to make online shopping safer and more transparent. Every seller must pass OCR-assisted business & identity document screening (with human administrator oversight) before listing products, and every packed order receives a unique cryptographically hashed QR seal that customers can scan upon delivery to verify the registered platform order or report mismatches.

---

## Table of Contents

1. [Project Overview & Problem Statement](#1-project-overview--problem-statement)
2. [Key Features & Modules](#2-key-features--modules)
3. [How AI Works — RapidOCR, Document Extraction & Field Matching](#3-how-ai-works--rapidocr-document-extraction--field-matching)
4. [Complete Project Workflow & Architecture](#4-complete-project-workflow--architecture)
5. [Technology Stack](#5-technology-stack)
6. [Screenshots](#6-screenshots)
7. [Installation & Local Setup](#7-installation--local-setup)
8. [Render Deployment Information](#8-render-deployment-information)
9. [Database & File Storage Details](#9-database--file-storage-details)
10. [Future Enhancements & Contributors](#10-future-enhancements--contributors)

---

## 1. Project Overview & Problem Statement

### The Problem
Online marketplaces commonly face two trust gaps:
- **Unverified or misrepresented sellers:** Fraudulent storefronts can list items using mismatched business details, borrowed registration documents, or altered identity proofs.
- **Post-dispatch delivery disputes:** Customers often have no straightforward way at the doorstep to confirm whether a delivered parcel matches the actual platform order placed with an approved seller.

### The TrustCart Solution
TrustCart addresses both gaps with clear, grounded guardrails:
1. **Upfront Seller Document Screening:** Sellers upload business registration, owner identity, supporting tax/licence documents, and optional GST certificates / authorisation letters. An OCR and rule-based verification pipeline compares extracted document text against registration form entries and computes a structured report for administrators.
2. **Enforced Product Listing Gate:** Unapproved, pending, rejected, suspended, or action-required sellers are blocked at the backend (`@approved_seller_required`) from creating or exposing public listings.
3. **QR-Linked Order Verification:** During packing, sellers complete an item-by-item checklist before issuing an opaque verification token (`<APP_BASE_URL>/verify/<token>`). Only a SHA-256 hash of the token is stored in the database (`order_verification_tokens`), keeping customer PII off printed labels.

> **Factual Scope Note:** OCR and rule checks screen seller registration documents as an aid for administrators—they do not verify external government portals automatically (unless an optional GST API provider is configured), and QR verification resolves to the registered platform order rather than inspecting product photos.

---

## 2. Key Features & Modules

![TrustCart-AI Core System Modules](docs/images/modules-overview.jpg)

### Customer Module
- **Verified Storefront & Catalog:** Browse category split-cards and search/filter active, in-stock products sold exclusively by approved sellers.
- **Cart & Order Tracking:** Multi-seller cart splits checkout cleanly into per-seller orders with full status history (`placed` -> `confirmed` -> `packing` -> `packing_completed` -> `ready_for_delivery` -> `delivered`).
- **Live Camera & Photo QR Verification:** Built-in WebRTC camera scanner (`jsQR.js`) plus server-side OpenCV fallback (`/verify`) for uploaded QR photos.
- **Order Receipt & Mismatch Reporting:** Customers confirm delivery receipt or file structured mismatch reports / QR label problem reports with uploaded photo evidence.

### Seller Module
- **Business Onboarding & Document Upload:** Register with owner/business details, optional GSTIN, role (`owner`, `authorized_representative`, `employee`), and PDF/JPG/PNG uploads (magic-byte and size validated).
- **Action Required — Edit Details & Single-Document Resubmission:**
  - When verification detects mismatched, missing, unreadable, or expired fields (or an admin requests corrections), the Seller Dashboard highlights **Document Verification Failed – Action Required** with exact per-document reasons and admin remarks.
  - Sellers can **Edit Details** (saving corrected owner/business fields without losing uploaded valid files), **Preview** existing documents, or **Re-upload** only the flagged document(s) with client-side image/PDF preview before clicking **Resubmit for Verification**.
  - Previous file versions remain preserved (`is_current = 0`, incremented `attempt`).
- **Product Management & Packing Workflow:** Approved sellers manage catalog inventory, inspect orders, check off packed items, generate/print order QR seals, and mark deliveries.

### Admin Module
- **Seller Review & Action Required Queues:** Filter sellers by status (`action_required`, `review_required`, `pending`, `corrections_requested`, `approved`, `rejected`, `suspended`), inspect per-document OCR output, extracted text, duplicate file-hash alerts, and verification runs.
- **GST Ownership Verification (Advisory):** Cross-check entered GSTIN structure, PAN entity-type consistency, state code, business/proprietor name, and official GST taxpayer records (manual portal entry or optional API lookup).
- **Decisions, Audit Logs & Dispute Resolution:** Approve, request corrections (with mandatory remarks), reject, suspend, or reactivate sellers; review customer mismatch reports and QR issue reports with an immutable `admin_audit_logs` trail.

---

## 3. How AI Works — RapidOCR, Document Extraction & Field Matching

TrustCart separates **text extraction** (`services/ocr_service.py`), **field parsing & normalization** (`services/document_fields.py`), and **decision scoring** (`services/seller_verification.py`):

1. **Multi-Format Document Ingestion (`services/ocr_service.py`)**
   - **PDFs:** Extracts embedded text via `pypdf` first; if scanned or sparse, rasterizes up to `4` pages via `pypdfium2` and runs OCR.
   - **Images:** Validates PNG/JPEG integrity and pixel limits (`Pillow`), then runs **RapidOCR (`rapidocr-onnxruntime`)** (with optional Tesseract fallback) to produce confidence-scored text rows preserving `(x, y)` coordinates.
2. **Row-Aware Field Extraction (`services/document_fields.py`)**
   - Pattern-matches labels such as Business Name, Registration Number, Address, Owner Name, ID Number, Business Type, Issue Date, and Expiry Date—including multi-line wrapped addresses.
   - Flags synthetic demo markers, unexpected document types, low OCR confidence (`< 0.80`), corrupted files, and expired certificates.
3. **Normalized & Three-Band Fuzzy Name Matching**
   - Owner names are Unicode-normalized (`NFKC`), stripped of punctuation and honorifics (`Mr`, `Mrs`, `Ms`, `Dr`, etc.), collapsed for whitespace, and compared word-order-tolerantly (`compare_names` / `name_similarity`):
     - **Match (`auto-pass`):** Exact normalized match (e.g., `Ananya Rao` vs `ANANYA RAO` or `Ananya  Rao`) or similarity `>= 0.92` without single-letter initial ambiguity.
     - **Admin Review (`review_required`):** Similarity between `0.75` and `0.92` or single-initial abbreviations (e.g., `Ananya R0`, `Ananya R`).
     - **Mismatch:** Similarity `< 0.75` (e.g., `Rahul Sharma`).
   - Business names ignore legal suffixes (`Pvt Ltd`, `Private Limited`, `LLP`, etc.) via `business_name_similarity`.
   - Registration numbers require exact normalized alphanumerics (zero partial credit).
4. **Scoring & Safeguard Gates (`decide()` in `services/seller_verification.py`)**
   - **>= 75% match & zero safeguards:** Eligible for automatic approval (`approved`), unless an identifier mismatch, owner name mismatch/review flag, expired document, missing required field, duplicate file hash, processing error, or low OCR confidence triggers manual review.
   - **61% – 74% (or safeguard triggered):** Sent to **`review_required`** for administrator decision (and editable by the seller if mismatches/issues exist).
   - **<= 60%:** Automatically marked **`rejected` (`auto_reject`)**, surfacing the **Action Required** edit & single-document resubmission flow on the Seller Dashboard.

---

## 4. Complete Project Workflow & Architecture

### Architecture Overview

![TrustCart-AI End-to-End Technical Architecture](docs/images/architecture.jpg)

### Verification & Order Lifecycle

```mermaid
flowchart LR
    A[Seller Registration & 3-4 Docs] --> B[RapidOCR + Field Matcher + GST Check]
    B -->|Match >= 75% & No Safeguards| C[Verified / Approved]
    B -->|Mismatch / <= 60% / Admin Request| D[Action Required]
    D --> E[Edit Details or Re-upload Single Doc]
    E --> F[Resubmit -> Pending Verification]
    F --> B
    C --> G[List Products]
    G --> H[Customer Order & COD Checkout]
    H --> I[Seller Packing Checklist + QR Seal]
    I --> J[Customer Scans QR on /verify]
    J --> K[Confirm Receipt or Report Mismatch]
```

---

## 5. Technology Stack

| Layer | Technologies Used |
|---|---|
| **Backend & WSGI** | Python `3.12.10`, Flask `<4,>=3.0`, Flask-WTF (CSRF), Werkzeug (`ProxyFix`, `scrypt` password hashing), Gunicorn (`22–24`) |
| **OCR & Document Parsing** | `rapidocr-onnxruntime`, `pypdf`, `pypdfium2`, `Pillow`, `numpy` (+ optional `pytesseract`) |
| **QR Generation & Decoding** | `qrcode[pil]`, `opencv-python-headless` (multi-scale + ArUco fallback), client-side `jsQR.js` + WebRTC |
| **Database** | PostgreSQL (`psycopg[binary] >=3.2,<4` on Render) & SQLite (WAL mode for local development) |
| **Frontend UI** | Jinja2 server-rendered templates, Pure CSS Custom Properties (Grid/Flexbox), Vanilla JS (`main.js`, `scan.js`), Google Fonts (`Plus Jakarta Sans`, `Inter`) |
| **Testing** | `pytest >= 8.0` (unit + integration suite across auth, security, OCR, GST, orders, QR, and deployment) |

---

## 6. Screenshots

| Storefront Homepage | Shop by Category |
| :---: | :---: |
| ![TrustCart Homepage](docs/screenshots/home.png) | ![TrustCart Categories](docs/screenshots/categories.png) |

| Verified Product Catalogue | Customer & Seller Login |
| :---: | :---: |
| ![TrustCart Catalogue](docs/screenshots/catalogue.png) | ![TrustCart Login](docs/screenshots/login.png) |

| Dedicated Admin Login | Package QR Verification |
| :---: | :---: |
| ![TrustCart Admin Login](docs/screenshots/admin_login.png) | ![TrustCart QR Verification](docs/screenshots/verify.png) |

---

## 7. Installation & Local Setup

> You can run TrustCart from the repository root (`app.py`, using `app/templates` and `app/static`) or inside `backend/` (using `frontend/templates` and `frontend/static`). Both share synced routes, services, and schemas.

### 1. Clone the Repository
```bash
git clone https://github.com/varshahikity/TrustCart.git
cd TrustCart
```

### 2. Create a Python 3.12 Virtual Environment & Install Dependencies
**Windows (PowerShell):**
```powershell
cd backend
py -3.12 -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
```

**macOS / Linux:**
```bash
python3.12 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### 3. Configure Environment Variables
Copy `.env.example` to `.env` and update `SECRET_KEY`:
```powershell
Copy-Item .env.example .env
```

### 4. Initialize Database, Seed Demo Data & Create Admin
```powershell
.\venv\Scripts\python.exe -m flask --app app init-db
.\venv\Scripts\python.exe -m flask --app app seed-demo
.\venv\Scripts\python.exe -m flask --app app seed-qr-demo
.\venv\Scripts\python.exe -m flask --app app create-admin
```
`create-admin` prompts interactively for **Name** (also accepted as Admin Username), **Email**, and hidden **Password** (minimum 8 characters with at least one letter and one number).

### 5. Run the Development Server
```powershell
.\venv\Scripts\python.exe -m flask --app app run --host 127.0.0.1 --port 5000 --debug
```
Open `http://127.0.0.1:5000`.

### 6. Run Tests
```powershell
.\venv\Scripts\python.exe -m pytest -v
```

#### Local Demo Accounts (`seed-demo`)
- **Approved Seller 1:** `seller1@demo.trustcart.local` / `Demo@12345`
- **Approved Seller 2:** `seller2@demo.trustcart.local` / `Demo@12345`
- **Pending Seller 4:** `seller4@demo.trustcart.local` / `Demo@12345`
- **Customer:** `customer@demo.trustcart.local` / `Demo@12345`
- *(Demo accounts are synthetic local fixtures only; administrators must be created via `create-admin` or `bootstrap-admin`.)*

---

## 8. Render Deployment Information

TrustCart includes a ready-to-deploy Blueprint ([`render.yaml`](render.yaml)), [`Procfile`](Procfile), and [`.python-version`](.python-version) (`3.12.10`).

### Blueprint Architecture (`render.yaml`)
- **Web Service (`trustcart-ai`):**
  - **Build:** `pip install -r requirements.txt`
  - **Start Command:**
    ```bash
    python -m flask --app app init-db && python -m flask --app app seed-demo && python -m flask --app app seed-qr-demo && python -m flask --app app bootstrap-admin && gunicorn app:app --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 120
    ```
    *(Single worker with 4 threads prevents RapidOCR memory spikes on 512 MB instances and avoids timeouts during OCR startup seeding; Gunicorn starts only if all database init and seeding commands succeed.)*
  - **Health Check:** `/healthz` (`200 {"status": "ok"}`)
- **PostgreSQL (`trustcart-db`):** Connected via `DATABASE_URL` (`fromDatabase`).

### Environment Variables

| Variable | Source / Required | Purpose |
|---|---|---|
| `DATABASE_URL` | Auto-wired (`render.yaml`) | PostgreSQL connection string (`postgres://` normalized to `postgresql://`; `?sslmode=require` auto-appended for `.render.com` external URLs). Required when `RENDER` is set. |
| `SECRET_KEY` | Auto-generated (`render.yaml`) | Signs Flask sessions and CSRF tokens. |
| `PYTHON_VERSION` | `3.12.10` (`render.yaml`) | Ensures `rapidocr-onnxruntime` wheel compatibility. |
| `SESSION_COOKIE_SECURE` | `"1"` (`render.yaml`) | Enforces HTTPS-only session cookies behind Render's TLS `ProxyFix`. |
| `ADMIN_NAME`, `ADMIN_EMAIL`, `ADMIN_PASSWORD` | **Manual in Render Dashboard** | Consumed idempotently by `bootstrap-admin` on startup to create your initial admin account without storing credentials in Git. |
| `APP_BASE_URL` | Optional | Automatically falls back to `RENDER_EXTERNAL_URL` so generated QR verification links point to your live HTTPS domain. Set only if using a custom domain. |
| `UPLOAD_FOLDER` | Optional (Paid Persistent Disk) | Override default `uploads/` directory (e.g., `/var/data/uploads`). |
| `GST_PROVIDER` / `GST_API_*` | Optional (`manual` default) | Enables automated external GST lookup when set to `api`. |

### Render Deployment Checklist
- Ensure `trustcart-ai` and `trustcart-db` are provisioned in the **same Render region** when using the internal `dpg-...-a` connection string (otherwise use the **External Database URL**).
- Production runs refuse to fall back to ephemeral SQLite when `RENDER` is enabled without `DATABASE_URL`.

---

## 9. Database & File Storage Details

### Schema & Cross-Engine Compatibility
- **PostgreSQL Schema:** [`database/schema_pg.sql`](database/schema_pg.sql) (v5) uses `SERIAL PRIMARY KEY`, `DOUBLE PRECISION`, `LOWER(email)` unique indexing, `ON CONFLICT DO NOTHING`, and UTC text timestamps.
- **SQLite Schema:** [`database/schema.sql`](database/schema.sql) supports local development and in-place v3 -> v4 -> v5 migrations.
- **Cross-Engine Layer (`app/db.py`):** Translates `?` placeholders, `datetime('now')`, `INSERT OR IGNORE`, `LIKE` -> `ILIKE`, executes DDL scripts statement-by-statement (`_split_sql_statements`), exposes `PgRow` for both column-name and integer-index access, and safely retries transient container-startup DB connections (`_connect_postgres`).
- **Core Tables:** `users`, `seller_profiles`, `seller_documents` (`is_current` & `attempt` version tracking), `verification_runs`, `categories`, `products`, `cart_items`, `orders`, `order_items`, `order_status_history`, `order_verification_tokens`, `verification_events`, `mismatch_reports`, `report_evidence`, `qr_issue_reports`, `notifications`, `admin_audit_logs`, `gst_official_records`, `gst_checks`.

### Secure File Uploads & Persistence
- **Upload Security (`services/file_utils.py`):** Enforces a 5 MB per-file / 24 MB request limit, inspects file magic bytes (rejecting spoofed extensions, `.exe`, scripts), stores files outside `static/` under random UUID names (`uploads/seller_documents/`, `uploads/mismatch_evidence/`, `uploads/product_images/`, `uploads/qr_codes/`), and logs SHA-256 digests for cross-seller duplicate detection.
- **Private Access Control:** Seller documents are never statically served—admins access them via `/admin/documents/<doc_id>` (`@login_required("admin")`) and sellers can preview only their own documents via `/seller/documents/<doc_id>` (`seller_id` + `realpath` traversal guard).
- **Render Storage Note:** Render Free tier containers use ephemeral local storage (files reset on redeploy while PostgreSQL persists; `seed-qr-demo` automatically restores missing demo QR PNGs). For persistent user uploads in production, upgrade to a Render **Starter** plan with a Persistent Disk (`mountPath: /var/data`, `UPLOAD_FOLDER=/var/data/uploads`) or integrate S3/R2 object storage.

---

## 10. Future Enhancements & Contributors

### Future Enhancements
- S3 / Cloudflare R2 object-storage backend in `services/file_utils.py` for stateless multi-instance uploads
- Automated taxpayer verification via authorized GST API providers (`GST_PROVIDER=api`)
- Asynchronous background worker queue (e.g., Celery / RQ + Redis) for high-volume OCR verification
- Email / webhook notifications for seller approval, Action Required alerts, and order status updates

### Contributors
- **Varsha H S** ([@varshahikity](https://github.com/varshahikity)) — Project Creator & Lead Developer
- **Team TrustCart**
