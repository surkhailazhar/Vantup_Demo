# VantUP upload-first demo

This is an upload-first launcher for your **existing** VantUP v8.4 synthetic demo app.py. It does not auto-load the synthetic reports. It calls the same SAP import, projection, prioritization and buyer-workflow functions from the existing app.

## Deployment
1. Keep the current `app.py` in the repository.
2. Add `upload_app.py` from this package to the same repository root.
3. Ensure `requirements.txt` (with `.txt` extension) is in the repository root.
4. In Streamlit Cloud app settings, change **Main file path** to `upload_app.py`. If the setting cannot be changed, create a new app pointing at the same repository and this file.
5. Reboot/redeploy.
6. Upload EPP, MMC and Stock, then click **Calculate priorities**.

## Data protection
This is a demo deployment, not a security-approved customer environment. It reuses local SQLite workflow persistence from the existing demo. It stores selected material, supplier and PO identifiers and action history. Do not upload confidential SAP exports to a public/unapproved deployment. Use the synthetic files first. The underlying v8.4 engine includes customer-specific assumptions that require validation for any different SAP environment.

## Notes
- Requires existing v8.4 demo `app.py`; this ZIP intentionally does not replace it.
- The UI will not calculate until all three files are supplied.
- Uses the real v8.4 processing pipeline, not a newly invented priority algorithm.
