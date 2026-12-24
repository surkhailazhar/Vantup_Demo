# VantUP synthetic demo (v8.4 engine)

This package contains a **separate demonstration deployment** of the supplied v8.4 Streamlit application. It uses only fabricated SAP-like Excel inputs. No real SAP exports or Turso credentials are included.

## Run locally

```bash
python -m pip install -r requirements.txt
streamlit run app.py
```

## Deploy separately

1. Create a **new private repository** for this demo; do not replace the live VantUP repository.
2. Upload the contents of this ZIP to the repository.
3. Deploy `app.py` as a **separate** Streamlit Community Cloud app.
4. Restrict app access to invited demo viewers. Do **not** set `TURSO_DATABASE_URL` or `TURSO_AUTH_TOKEN`. This demo forces local SQLite regardless.
5. Do not upload real customer SAP data. The demo automatically loads its own synthetic reports and does not expose the normal upload flow.

## Important limitations

- The demo uses the supplied v8.4 decision engine; it is **not a new production release**.
- The fictional scenarios are illustrative, not a complete accuracy test or proof of ROI.
- Local SQLite records are demo-only and may disappear after redeployment. No multi-user tenant isolation is implemented.
- Do not treat the example PO values as savings or real commercial impact.
- The original v8.4 legacy code remains in this demo source; production hardening is still required.
- This package is intentionally separate from any live company data and database.
