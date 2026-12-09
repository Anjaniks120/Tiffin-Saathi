# tiffin.saathi — Good food. Right on time. Always.

A locally runnable development MVP for browsing homestyle food, planning deliveries by date and time slot, simulated prepaid checkout, cash on delivery, kitchen administration, and assigned delivery routes.

`tiffin.saathi` is an everyday food companion for hostel life: freshly prepared meals delivered on a resident's schedule. Set the optional `APP_LOCATION` environment variable to show the service location in the site header; it is intentionally blank by default.

## Stack and local data

- Python 3.10+ and Flask
- SQLite, initialized from the SQL schema in `app.py` (also kept as `migrations/001_init.sql`)
- Plain responsive HTML, CSS, and JavaScript; no frontend build step or paid service
- Passwords use PBKDF2-HMAC-SHA256 and sessions use Flask's signed, HTTP-only cookie

The requested Next.js/TypeScript/Prisma stack could not be bootstrapped in this workspace: the installed npm launcher fails with a Windows `EPERM` while resolving `C:\Users\anjan`. Flask and SQLite are available, so this MVP uses those local runtimes and retains the requested product flows. Orders, price snapshots, and payment records are stored in SQLite, not hardcoded into the page.

## Run locally

1. Install Python 3.10 or newer.
2. Open PowerShell in this folder and create a virtual environment:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install -r requirements.txt
   ```

3. Optionally set a local session secret and database path:

   ```powershell
   $env:SECRET_KEY = "a-long-random-local-secret"
   # $env:TIFFIN_DB = "$PWD\tiffin.db"
   $env:TIFFIN_BACKUP_DIR = "$PWD\backups"
   ```

4. Start the app:

   ```powershell
   python app.py
   ```

5. Open http://127.0.0.1:5000. The database and demo data are created on first startup.

Create a verified SQLite backup at any time with `flask --app app backup-db --keep 14`. The app uses SQLite's online backup API, so it can take a consistent backup while the server is running. In local development, backups are written to `./backups` unless `TIFFIN_BACKUP_DIR` is set.

## Deploy on Vercel with Turso

Local development continues to use the `sqlite3` module and `TIFFIN_DB`. When both `TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN` are set, the app uses the official `turso_serverless` DB-API driver for remote Turso access. If only one is set, startup fails with a configuration error. Production mode is forced when Vercel or remote Turso is detected, so test payments stay disabled and COD remains the only production payment method.

The remote app does not seed demo data, run local SQLite runtime migrations, or alter the schema on serverless cold starts. Migrate the existing database first, then deploy. The migration opens the source file read-only, checks integrity and foreign keys, preserves IDs, hidden rowids and AUTOINCREMENT sequences, creates the existing schema and indexes, and verifies table row counts. It refuses to write when the destination has application tables. If a migration fails after creating destination tables, keep the source untouched and use a new empty Turso database for a retry.

1. Create a Turso cloud database using the SQLite/Turso database engine, then obtain its database URL and auth token. The Python integration uses `turso_serverless` for Turso databases; the separate `libsql` package targets legacy libSQL databases. The migration copies every account, including local demo accounts if present, so review or change those credentials before using the migrated database for live customers.
2. In the shell used for migration, set `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`, and a stable `SECRET_KEY` of at least 32 characters. Keep the token and secret out of source control.
3. Install dependencies and copy the existing local data:

   ```powershell
   python -m pip install -r requirements.txt
   $env:TURSO_DATABASE_URL = "libsql://your-db-name-your-org.turso.io"
   $env:TURSO_AUTH_TOKEN = "your-database-token"
   $env:SECRET_KEY = python -c "import secrets; print(secrets.token_hex(32))"
   python scripts/migrate_sqlite_to_turso.py --source .\tiffin.db
   ```

4. Connect the repository to Vercel and add `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`, and `SECRET_KEY` to the Production environment in Project Settings. Also set `TIFFIN_ENV=production`; set `APP_LOCATION` and `TRUSTED_PROXY_HOPS` only if needed. Do not set `TIFFIN_DB` on Vercel: its filesystem is ephemeral.
5. Deploy with `vercel --prod`. `app.py` exports the Flask object Vercel discovers; `vercel.json` sets a 30-second function ceiling. Assets live under `public/static/`, so Vercel's CDN serves the same `/static/...` URLs used in local development.
6. Check `/healthz`, sign in with a migrated account, then place and cancel a COD order in a test database before accepting customer orders. Use Turso's managed backup/restore facilities for remote backups; `backup-db` works only with local SQLite files.

For a real-cloud integration check, provision a separate disposable Turso test database and set `TURSO_TEST_DATABASE_URL` and `TURSO_TEST_AUTH_TOKEN`. Then run `python -m unittest discover -s tests -v`. That test creates and removes a uniquely named table in the configured test database. Do not point these variables at a production database.

## Deploy with Docker

The image runs Gunicorn with the Flask debugger disabled, requires persistent storage for both `/data` (SQLite) and `/backups`, and does not create demo accounts. Production refuses a missing or shorter-than-32-character `SECRET_KEY`. Generate one with `python -c "import secrets; print(secrets.token_hex(32))"`; keep it private and stable across restarts. Configure TLS termination at the deployment platform. Create the first administrator interactively against the persistent database volume:

```sh
docker build -t tiffin .
docker run --rm -it -e SECRET_KEY="replace-with-a-random-secret-of-at-least-32-characters" -v tiffin-data:/data -v tiffin-backups:/backups tiffin flask --app app create-admin
docker run -d --name tiffin -p 8080:8080 -e SECRET_KEY="replace-with-a-random-secret-of-at-least-32-characters" -v tiffin-data:/data -v tiffin-backups:/backups tiffin
```

Open http://localhost:8080 for a local Docker smoke check. On a hosting platform, attach persistent volumes at `/data` and `/backups`, set `TIFFIN_ENV=production` and a secret key, and route HTTPS traffic to port 8080. If exactly one trusted reverse proxy sits in front of Flask, set `TRUSTED_PROXY_HOPS=1`; leave it at `0` for direct access. Only trust proxy headers from infrastructure you control. The app enables HTTP-only SameSite cookies, secure production cookies, HSTS, CSRF checks, a strict host-only cookie name, request-size limits, API no-store caching, and database-backed login throttling. Health checks verify that the configured database can be queried.

Schedule this command daily in the host's scheduler to create a retained set of 14 verified backups in the separate backup volume:

```sh
docker exec tiffin flask --app app backup-db --keep 14
```

The backup command keeps the newest 14 app-generated backup files. For recovery, stop the app, copy a verified backup over `/data/tiffin.db`, then start the app again. For disaster recovery, periodically copy backups off the host as well; two local volumes do not protect against loss of the whole host. A local SQLite file should stay on one application instance and one Gunicorn worker. For Vercel, use the Turso remote setup above; review write throughput and session sharing before scaling customer traffic substantially.

Production disables seeded demo users and hides demo credentials in the login form. Run `flask --app app create-admin` to create an administrator. Login attempts are rate-limited per hashed email and client address; if TLS is terminated at a trusted proxy, set `TRUSTED_PROXY_HOPS` so client addresses are read correctly.

## Demo accounts

These development-only accounts are seeded into a new local database. Change or remove them before using any non-local deployment.

| Role | Email | Password |
| --- | --- | --- |
| Admin | `admin@example.com` | `admin123` |
| Customer | `customer@example.com` | `customer123` |
| Delivery partner | `delivery@example.com` | `delivery123` |

## What works

- Customer registration, login, profile, catalogue search, category, diet and price range filters, price sorting, and clear-filter/empty states
- Direct category pages at `/menu`, `/menu/breakfast`, `/menu/lunch`, `/menu/dinner`, `/menu/healthy`, `/menu/salads`, `/menu/snacks`, `/menu/beverages`, and `/menu/combos`; all use the same live catalogue API and browser back/forward navigation
- Persistent browser cart, server-priced checkout, delivery address, and saved customer details
- Breakfast, lunch, and dinner slots in Asia/Kolkata time; booking horizon, slot cutoff, capacity, active state, and cancellation cutoff are enforced on the server
- Transactional SQLite order and order-item creation with immutable name/price snapshots
- COD orders and local test payments with success/failure outcomes; no card fields or real payment calls
- Test payments are rejected by the backend in production mode; the checkout hides the test option there
- Customer order tracking and cancellation, including simulated refund state for successful test payments
- Saved menu favourites, transactional per-product stock limits, and in-app order status notifications
- Multiple saved delivery addresses with per-customer ownership checks and address selection at checkout
- Server-calculated coupons with minimum order, percent/fixed discount, optional cap/use limit, expiry, optional customer restriction, and admin create/disable controls
- Verified-purchase reviews limited to delivered order items, held for admin moderation before publication
- Product ratings and homepage review snippets use only published customer reviews; bestsellers use completed order quantities
- Customer support requests with private customer views, admin status/reply handling, and in-app update notifications
- Admin order dashboard, status updates, partner assignment, people list, food create/edit/deactivate/stock, coupon/review/support management, and booking/slot controls
- Delivery partners see only assigned orders and can mark pickup, delivery, and COD collection; while an order is out for delivery they can explicitly share browser GPS location, which its customer can track on a map until delivery is completed
- Customer order history offers Track order and Reorder actions; live location is visible only to the order owner, and reorder adds currently available items back to the cart at current catalogue prices

The weekly planner lets a signed-in customer build, save, view, and delete a seven-day meal plan. It validates meals, dates, quantities, availability and estimated prices on the server. Saved plans do not reserve inventory or delivery slots; each meal still needs to be scheduled as its own order. Subscription pause/resume and renewals, an item-by-item combo builder, PIN-code serviceability, Razorpay (or another real payment provider), tax rules, verified nutrition facts, outbound email/SMS/push notifications, and live delivery ETAs still need product rules, a verified data source, or provider credentials. Those features are not represented as working integrations. Category subcategories, addresses, coupons, reviews, support tickets, notifications, favourites and meal plans are stored in SQLite; existing products are shown with only their configured catalogue data.

## Database and migrations

The database is initialized from `migrations/001_init.sql`; startup applies the idempotent compatibility changes in `app.py` (including migrations `002` through `007`). Migration `007_delivery_locations.sql` adds only the latest temporary GPS point per active delivery order. SQLite uses foreign keys, WAL journaling, full synchronization, and a busy timeout. Set `TIFFIN_DB` to a persistent mount; use `TIFFIN_BACKUP_DIR` for a separately mounted backup location. `flask --app app backup-db --keep 14` creates an integrity-checked online backup.

Vercel's serverless filesystem is not a durable place to keep the local SQLite file. For Vercel, the app connects over HTTP to the managed Turso database; local SQLite remains available for development and backup. Before deploying a version that uses live delivery location, apply `migrations/007_delivery_locations.sql` once to the Turso database; the app intentionally does not run remote schema changes at startup. No live payment, email, SMS, or push provider credentials are configured by this project.

To reset the local demo data, stop the app and remove `tiffin.db`; the next start seeds a fresh database. If `TIFFIN_DB` points elsewhere, remove that file instead.

## Tests

Run the standard-library test suite with:

```powershell
python -m unittest discover -s tests -v
```

Tests cover customer sign-in, scheduled COD creation, capacity and stock enforcement, cutoff enforcement, test payment success/failure recording, coupon quoting/expiry/customer restrictions and admin management, address ownership and checkout snapshots, verified review moderation, support ticket privacy/replies, notification ownership/read state, role restrictions, and delivery assignment boundaries.

## Development notes

- All order and slot times use the Asia/Kolkata timezone. Delivery date and slot stay separate from order creation time.
- Test prepaid mode never accepts card details and never contacts a payment gateway.
- Local demo data includes 22 food items, 8 categories, and 12 half-hour meal slots. Category pages use stored subcategories and product counts from available catalogue records. Customer favourites require sign-in and are saved per account. Admins can add/remove empty categories and edit product subcategories from the dashboard.
- Menu cards use name-mapped food photos; new catalogue items without a mapped image show a neutral "Photo coming soon" treatment rather than an unrelated dish. The hero uses an Unsplash photo, and typography loads from Google Fonts. All core workflows and storage work without those remote visuals.
- The Flask development server is intended for localhost experimentation, not public production hosting. Docker provides the production WSGI server and TLS-ready cookie/security settings. Before handling real customers or money, complete a deployment-specific security review, configure monitoring and scheduled off-host backups, and replace simulated payments with a compliant provider only if needed. Configure a real service-area check before advertising delivery coverage.

### Food image credits

The Poha menu image is [Homemade poha in a steel bowl](https://commons.wikimedia.org/wiki/File:Home_made_poha_served_on_a_steel_bowl_with_a_spoon_placed_on_a_table.jpg) by Subhrajyoti07, and the Aloo Paratha image is [Aloo Paratha](https://commons.wikimedia.org/wiki/File:Aloo_Paratha.jpg) by Gannu03. Both are licensed under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). The remaining mapped menu images use the Unsplash License.

