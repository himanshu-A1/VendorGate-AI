"""Executes app.py end to end against a fake `streamlit` module.

This catches typos, bad variable names and logic errors on every page. It does
NOT check how the page looks: run `streamlit run app.py` for that.
Usage:  python tests/smoke_ui.py
"""
import os
import runpy
import sys
import tempfile
from unittest.mock import MagicMock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
os.environ["VENDORGATE_DB"] = os.path.join(tempfile.mkdtemp(), "ui.db")
sys.path.insert(0, ROOT)


class SessionState(dict):
    __getattr__ = dict.get

    def __setattr__(self, k, v):
        self[k] = v


def make_st(state, pressed=(), texts=None, upload=None):
    st = MagicMock()
    st.session_state = state
    st.secrets = {}
    def col():
        c = MagicMock()
        c.text_input.return_value = ""
        c.multiselect.return_value = []
        c.selectbox.side_effect = lambda label, options, **kw: options[0]
        c.button.side_effect = lambda label, **kw: label in pressed
        return c
    st.columns.side_effect = lambda spec, **kw: [col() for _ in range(spec if isinstance(spec, int) else len(spec))]
    st.tabs.side_effect = lambda labels: [MagicMock() for _ in labels]
    st.radio.side_effect = lambda label, options, key=None, **kw: state.setdefault(key, options[0])
    st.selectbox.side_effect = lambda label, options, format_func=None, key=None, **kw: (
        [format_func(o) for o in options] if format_func else None,
        state.get(key, options[0]) if key else options[0])[1]
    st.text_area.side_effect = lambda label, value="", **kw: (texts or {}).get(label, value)
    st.text_input.side_effect = lambda label, **kw: (texts or {}).get(label, "")
    st.file_uploader.return_value = upload
    st.checkbox.return_value = True
    st.slider.return_value = 0.0
    st.multiselect.return_value = []
    st.button.side_effect = lambda label, **kw: label in pressed
    return st


def run_app(nav, pressed=(), texts=None, state=None, upload=None):
    state = state if state is not None else SessionState()
    state["nav"] = nav
    st = make_st(state, pressed, texts, upload)
    sys.modules["streamlit"] = st
    for m in ("app", "db", "engine", "llm", "samples", "validators"):
        sys.modules.pop(m, None)
    runpy.run_path(os.path.join(ROOT, "app.py"), run_name="app_under_test")
    return st, state


def md_calls(st):
    calls = list(st.markdown.call_args_list) + list(st.empty.return_value.markdown.call_args_list)
    return " ".join(str(c.args[0]) for c in calls if c.args)


def main():
    from_pages = ["Verify a vendor", "Dashboard", "Run details", "Rules and assumptions"]
    # 1) idle pages render with an empty database
    for p in from_pages:
        run_app(p)
        print("ok  idle:", p)

    # 2) live run of the default sample
    st, state = run_app(from_pages[0], pressed=("Run verification",))
    html = md_calls(st)
    assert "Intake and case linking" in html and "APPROVED" in html, "live run did not render stages or banner"
    assert state.get("last") and state["last"]["decision"]["status"] == "APPROVED"
    print("ok  live run -> APPROVED, stages rendered:", html.count('class="stage'))

    # 3) static re-render of last result, then dashboard + details with data
    run_app(from_pages[0], state=state)
    print("ok  re-render of last result")
    st, state = run_app(from_pages[1], pressed=("Reset and run all samples",), state=state)
    print("ok  dashboard with self-test")
    st, state = run_app(from_pages[1], state=state)
    print("ok  dashboard with data")
    st, state = run_app(from_pages[2], state=state)
    print("ok  run details")

    # 4) human review path: approve a pending run with a note
    import db
    pending = next(r for r in db.list_runs() if r["status"] == "PENDING")
    state["sel_run"] = pending["id"]
    run_app(from_pages[2], pressed=("Approve manually",), texts={"Your name": "Tester", "Reason (required)": "Proof received by email"}, state=state)
    after = db.get_run(pending["id"])
    assert after["final_status"] == "APPROVED" and after["reviewed_by"] == "Tester", after["final_status"]
    print("ok  human override -> APPROVED and audited")

    # 5) invalid JSON shows an error, does not crash
    st, _ = run_app(from_pages[0], pressed=("Run verification",), texts={"Submission (editable JSON)": "{not json"})
    assert st.error.called
    print("ok  invalid JSON handled")

    # 6) an uploaded file must replace the sample in the editor AND be the one that runs
    class FakeUpload:
        name, size, file_id = "my_vendor.json", 900, "abc123"
        def getvalue(self):
            return open(os.path.join(ROOT, "test_inputs", "llm_test_3_approved.json"), "rb").read()
    st, state = run_app(from_pages[0], pressed=("Run verification",), upload=FakeUpload())
    kw = st.text_area.call_args.kwargs
    assert "Cedar Ridge Consulting LLC" in kw["value"] and kw["key"].startswith("txt_up_"), "editor does not show the uploaded file"
    assert "Veridian" not in kw["value"]
    assert state["last"]["decision"]["status"] == "APPROVED"
    import db as _db
    assert _db.get_run(state["last"]["run_id"])["vendor_name"] == "Cedar Ridge Consulting LLC", "ran the wrong submission"
    print("ok  uploaded file shown in editor and used for the run")
    print("\nUI smoke test passed.")


if __name__ == "__main__":
    main()
