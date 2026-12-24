"""VantUP upload-first launcher for the existing v8.4 demo app.py.
Keep original app.py alongside this file. No synthetic files are auto-loaded.
"""
from pathlib import Path
import hashlib
import streamlit as st

# Reuse the exact engine and UI functions from the existing demo without
# executing its automatic synthetic-demo entrypoint.
source_path = Path(__file__).resolve().parent / 'app.py'
if not source_path.exists():
    st.error('app.py is missing. Keep the existing VantUP demo app.py beside upload_app.py.')
    st.stop()
source = source_path.read_text(encoding='utf-8')
marker = '\ntry:\n    initialize_database()'
if marker not in source:
    st.error('This launcher expects the existing VantUP v8.4 demo app.py. Its startup section could not be located.')
    st.stop()
engine_source = source.split(marker, 1)[0]
engine_globals = {'__file__': str(source_path), '__name__': 'vantup_engine'}
exec(compile(engine_source, str(source_path), 'exec'), engine_globals)
for name in ('initialize_database', 'migrate_legacy_b1_to_m06', 'migrate_signal_based_work_package_ids',
             'migrate_v8_outcome_model', 'build_fast_operational_queue', 'render_fast_operations_fragment_v82',
             'run_database_admin', 'clear_fast_database_cache'):
    if name not in engine_globals:
        st.error(f'VantUP v8.4 function missing: {name}')
        st.stop()
try:
    for name in ('initialize_database', 'migrate_legacy_b1_to_m06',
                 'migrate_signal_based_work_package_ids', 'migrate_v8_outcome_model'):
        engine_globals[name]()
except Exception as exc:
    st.error(f'Unable to initialize the separate demo database: {type(exc).__name__}: {exc}')
    st.stop()

st.warning('UPLOAD-FIRST DEMO | Synthetic files are safe to demonstrate. Do not upload confidential SAP data to a public or unapproved deployment. This app saves selected procurement identifiers and workflow state locally.')
workspace = st.radio('Workspace', ['Work', 'Pilot results'], horizontal=True, key='upload_workspace')
if workspace == 'Pilot results':
    engine_globals['run_database_admin']()
    st.stop()

if 'fast_live_queue' not in st.session_state:
    st.subheader('Build the procurement priority queue')
    st.caption('Upload three compatible SAP Excel exports. VantUP detects the EPP header and joins EPP, MMC and Stock by the existing v8.4 logic.')
    with st.form('upload_first_vantup'):
        tester = st.text_input('Your name', value='Demo Buyer')
        c1, c2, c3 = st.columns(3)
        with c1:
            epp = st.file_uploader('1. External Procurement Planning (EPP)', type=['xlsx'], key='upload_epp')
        with c2:
            mmc = st.file_uploader('2. Monitor Material Coverage (MMC)', type=['xlsx'], key='upload_mmc')
        with c3:
            stock = st.file_uploader('3. Stock - Multiple Materials', type=['xlsx'], key='upload_stock')
        submitted = st.form_submit_button('Calculate priorities', type='primary')
    if submitted:
        if not tester.strip():
            st.error('Enter your name.')
        elif any(f is None for f in (epp, mmc, stock)):
            st.error('Upload all three Excel reports.')
        else:
            payloads = [f.getvalue() for f in (epp, mmc, stock)]
            if any(not p for p in payloads):
                st.error('One of the reports is empty.')
            else:
                try:
                    with st.spinner('Reading SAP reports and calculating buyer priorities...'):
                        from datetime import date
                        queue, detail, metadata = engine_globals['build_fast_operational_queue'](*payloads, date.today().isoformat())
                    st.session_state['fast_live_queue'] = queue
                    st.session_state['fast_package_detail'] = detail
                    st.session_state['fast_build_metadata'] = metadata
                    st.session_state['fast_source_names'] = [f.name for f in (epp, mmc, stock)]
                    st.session_state['fast_tester_name'] = tester.strip()
                    st.session_state['fast_refresh_id'] = hashlib.sha256(b''.join(payloads)).hexdigest()[:20]
                    engine_globals['clear_fast_database_cache']()
                    st.rerun()
                except Exception as exc:
                    st.error(f'Could not calculate priorities: {type(exc).__name__}: {exc}')
                    st.info('Check that the files are SAP-compatible EPP, MMC and Stock reports, with the expected header columns and supported quantity/date formats.')
    st.stop()

meta = st.session_state['fast_build_metadata']
c1, c2, c3 = st.columns(3)
c1.metric('Work packages', meta.get('work_packages', 0))
c2.metric('Buyers', meta.get('buyer_count', 0))
c3.metric('Evaluation date', meta.get('evaluation_date', ''))
if st.button('Upload new reports', type='secondary'):
    for key in ('fast_live_queue', 'fast_package_detail', 'fast_build_metadata', 'fast_source_names',
                'fast_refresh_id', 'v82_selected_buyers', 'v82_selected_package', 'fast_done_baseline_checked'):
        st.session_state.pop(key, None)
    engine_globals['clear_fast_database_cache']()
    st.rerun()
engine_globals['render_fast_operations_fragment_v82']()
