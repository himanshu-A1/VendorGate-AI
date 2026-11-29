"""VendorGate: vendor onboarding verification. Run with:  streamlit run app.py"""
from __future__ import annotations

import html
import json
import os
import time
from collections import Counter

import pandas as pd
import streamlit as st

try:
    import plotly.graph_objects as go
    HAS_PLOTLY = True
except ImportError:  # falls back to Streamlit's built-in bar charts
    HAS_PLOTLY = False

import db
import engine
import llm
import samples

st.set_page_config(page_title="VendorGate_@", page_icon="🛡️", layout="wide")

# Streamlit Cloud secrets -> env vars (so llm.py stays framework-free)
for _k in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY", "LLM_MODEL"):
    try:
        if _k in st.secrets and not os.environ.get(_k):
            os.environ[_k] = str(st.secrets[_k])
    except Exception:
        pass

db.init_db(samples.SEED_VENDORS)

PAGES = ["Verify a vendor", "Dashboard", "Run details", "Rules and assumptions"]

# Status pills sit on a dark banner: light background + dark text (high contrast).
STATUS_PILL = {"APPROVED": ("#5CD68A", "#0B2E1A"), "PENDING": ("#FFC94D", "#3A2A00"), "REJECTED": ("#FF9A91", "#3B0A07")}
# Icon colours are used on WHITE cards, so every one is dark enough to read.
SEV_UI = {"pass": ("✓", "#4A4F7A"), "info": ("i", "#4A4F7A"), "warn": ("!", "#8F5B00"), "review": ("◆", "#5B3DA0"),
          "fix": ("▲", "#A8520A"), "reject": ("✕", "#B42318"), "crit": ("✕", "#B42318")}
MANUAL_MINUTES = 12  # assumption: minutes an analyst spends reviewing one vendor by hand

# --------------------------------------------------------------------------
# Visual system
#   Palette (from the reference): deep indigo, mint green, soft grey page, white cards.
#   Contrast rule: dark indigo text on light surfaces, white / pale-lavender text on dark surfaces.
# --------------------------------------------------------------------------
CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Roboto:wght@400;500;700;900&display=swap');

:root {
  --ink:#17124F;      /* main text on light surfaces */
  --muted:#4A4F7A;    /* secondary text on light surfaces (7:1 on white) */
  --mint:#5CD68A; --mint-d:#43C176;
  --edge:#8D92C9;     /* input borders */
  --line:#D9DBF0;     /* card borders */
  --bg:#F4F5FA; --lav:#ECEEFF;
  --shadow:0 6px 20px rgba(23,18,79,.08);
}

/* ---------- Page + typography ---------- */
.stApp { background: var(--bg); }
.stApp, .stApp p, .stApp li, .stApp label, .stApp h1, .stApp h2, .stApp h3, .stApp h4,
.stApp td, .stApp th, .stApp button, .stApp input, .stApp textarea { font-family: 'Roboto', system-ui, sans-serif; }
span[data-testid="stIconMaterial"] { font-family: 'Material Symbols Rounded' !important; }
[data-testid="stHeader"] { background: transparent; }
.block-container { padding-top: 2.2rem; padding-bottom: 3rem; max-width: 1320px; }

.stApp [data-testid="stMarkdownContainer"] p,
.stApp [data-testid="stMarkdownContainer"] li { color: var(--ink); font-size: 1rem; line-height: 1.6; }
.stApp strong { color: var(--ink); font-weight: 700; }
.stApp h1, .stApp h2, .stApp h3, .stApp h4 { color: var(--ink); font-weight: 700; letter-spacing: -.01em; }
.stApp h3 { font-size: 1.35rem; margin-top: 1.2rem; }
.stApp hr { border-color: var(--line); }
[data-testid="stCaptionContainer"], [data-testid="stCaptionContainer"] p { color: var(--muted) !important; font-size: .9rem !important; line-height: 1.5; }

/* ---------- Hero (page header) ---------- */
.vg-hero { position: relative; overflow: hidden; border-radius: 18px; padding: 1.7rem 1.9rem; margin: 0 0 1.3rem 0;
  background:
    radial-gradient(circle at 90% 12%, rgba(54,176,170,.60) 0, rgba(54,176,170,0) 36%),
    radial-gradient(circle at 72% 100%, rgba(214,120,110,.38) 0, rgba(214,120,110,0) 30%),
    linear-gradient(120deg, #0E0B3D 0%, #17124F 45%, #2236B0 100%);
  box-shadow: 0 12px 32px rgba(23,18,79,.28); }
.vg-hero::after { content: ""; position: absolute; right: 1.6rem; bottom: .9rem; width: 190px; height: 106px; opacity: .95;
  background: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 160 90'><path d='M5 72 C 20 72 20 32 35 32 S 50 72 65 62 S 80 22 95 27 S 110 57 125 37 S 140 7 155 12' fill='none' stroke='%235CD68A' stroke-width='4' stroke-linecap='round' stroke-linejoin='round'/></svg>") no-repeat center / contain; }
.vg-h1 { color: #FFFFFF !important; font-size: 2rem; font-weight: 700; letter-spacing: -.01em; line-height: 1.2; position: relative; }
.vg-h2 { color: #DDE0FF !important; font-size: 1.05rem; line-height: 1.55; margin-top: .5rem; max-width: 62%; position: relative; }
@media (max-width: 760px) {
  .vg-hero::after { display: none; }
  .vg-h1 { font-size: 1.55rem; }
  .vg-h2 { max-width: 100%; }
}

/* ---------- Stage cards (white card, coloured left edge) ---------- */
.stage { background: #FFFFFF; border: 1px solid var(--line); border-left: 6px solid #8D92C9; border-radius: 14px;
  padding: .85rem 1.05rem; margin-bottom: .7rem; box-shadow: 0 4px 16px rgba(23,18,79,.07); }
.stage .sh { display: flex; align-items: center; gap: .65rem; flex-wrap: wrap; }
.stage .si { font-weight: 700; font-size: 1.1rem; width: 1.4rem; text-align: center; }
.stage .sn { font-weight: 700; font-size: 1.05rem; color: var(--ink) !important; }
.stage .sm { margin-left: auto; font-size: .85rem; font-weight: 500; color: var(--ink) !important; background: var(--lav);
  border-radius: 999px; padding: .15rem .75rem; }
.stage .sd { font-size: .9rem; color: var(--muted) !important; margin: .2rem 0 0 2.05rem; line-height: 1.45; }
.stage .f { display: flex; gap: .6rem; margin: .55rem 0 0 2.05rem; font-size: .95rem; line-height: 1.45; }
.stage .f div { color: var(--ink) !important; }
.stage .f .fd { font-size: .88rem; color: var(--muted) !important; margin-top: .1rem; }
.stage .fi { font-weight: 700; width: 1.1rem; text-align: center; flex: none; }
.st-pending { background: #FAFAFD; border-left-color: #C2C6E6; }
.st-pending .sn { color: var(--muted) !important; }
.st-running { background: #EEF1FF; border-left-color: #2F4BD8; }
.st-pass { border-left-color: #1F9D5B; } .st-info { border-left-color: #8D92C9; }
.st-warn { border-left-color: #E0A100; } .st-fix { border-left-color: #E07B12; }
.st-review { border-left-color: #7B5BD0; } .st-reject, .st-crit { border-left-color: #D92D20; }

/* ---------- Decision banner (dark card: white / pale text) ---------- */
.banner { position: relative; overflow: hidden; border-radius: 18px; padding: 1.3rem 1.5rem; margin: .4rem 0 1rem 0;
  background:
    radial-gradient(circle at 92% 10%, rgba(54,176,170,.55) 0, rgba(54,176,170,0) 38%),
    linear-gradient(120deg, #0E0B3D 0%, #17124F 55%, #2236B0 100%);
  box-shadow: 0 12px 30px rgba(23,18,79,.28); }
.banner::after { content: ""; position: absolute; right: 1.2rem; bottom: .6rem; width: 140px; height: 78px; opacity: .85;
  background: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 160 90'><path d='M5 72 C 20 72 20 32 35 32 S 50 72 65 62 S 80 22 95 27 S 110 57 125 37 S 140 7 155 12' fill='none' stroke='%235CD68A' stroke-width='4' stroke-linecap='round' stroke-linejoin='round'/></svg>") no-repeat center / contain; }
.banner .bs { display: inline-block; font-size: 1.15rem; font-weight: 700; letter-spacing: .02em; padding: .25rem 1rem; border-radius: 999px; position: relative; }
.banner .bh { color: #FFFFFF !important; font-size: 1.25rem; font-weight: 600; line-height: 1.4; margin-top: .75rem; max-width: 80%; position: relative; }
.banner .bm { color: #DDE0FF !important; font-size: .95rem; line-height: 1.5; margin-top: .45rem; max-width: 80%; position: relative; }
@media (max-width: 760px) { .banner::after { display: none; } .banner .bh, .banner .bm { max-width: 100%; } }

/* ---------- Sidebar (dark: white / pale text) ---------- */
[data-testid="stSidebar"] { background: linear-gradient(180deg, #0F0B3A 0%, #17124F 55%, #1B2A8C 100%) !important; border-right: none; }
[data-testid="stSidebar"] > div { background: transparent !important; }
.vg-brand { color: #FFFFFF !important; font-size: 1.7rem; font-weight: 900; letter-spacing: .01em; display: flex; align-items: center; gap: .55rem; margin: .2rem 0 .1rem 0; }
.vg-brand .vg-badge { background: var(--mint); color: #0B2E1A !important; font-size: .8rem; font-weight: 700; padding: .1rem .6rem; border-radius: 999px; }
[data-testid="stSidebar"] [data-testid="stCaptionContainer"],
[data-testid="stSidebar"] [data-testid="stCaptionContainer"] p { color: #D3D6FA !important; font-size: .9rem !important; }
[data-testid="stSidebar"] hr { border-color: rgba(255,255,255,.25) !important; }
[data-testid="stSidebar"] [data-testid="stRadio"] [role="radiogroup"] { gap: .45rem; }
[data-testid="stSidebar"] [data-testid="stRadio"] label { background: rgba(255,255,255,.09); border-radius: 10px; padding: .55rem .85rem; width: 100%; }
[data-testid="stSidebar"] [data-testid="stRadio"] label:hover { background: rgba(255,255,255,.18); }
[data-testid="stSidebar"] [data-testid="stRadio"] label:has(input:checked) { background: var(--mint); }
[data-testid="stSidebar"] [data-testid="stRadio"] label p { color: #FFFFFF !important; font-size: 1rem !important; font-weight: 500; }
[data-testid="stSidebar"] [data-testid="stRadio"] label:has(input:checked) p { color: #0B2E1A !important; font-weight: 700; }

/* ---------- Widget labels + inputs (dark text on white) ---------- */
[data-testid="stWidgetLabel"] p, [data-testid="stWidgetLabel"] label, [data-testid="stCheckbox"] p
  { color: var(--ink) !important; font-size: .98rem !important; font-weight: 500; }
.stApp textarea, .stApp input { background: #FFFFFF !important; color: var(--ink) !important; -webkit-text-fill-color: var(--ink) !important; caret-color: var(--ink); }
.stApp textarea { font-family: ui-monospace, 'SFMono-Regular', Menlo, Consolas, monospace !important; font-size: .9rem !important; line-height: 1.5; }
.stApp textarea::placeholder, .stApp input::placeholder { color: #6B6F99 !important; -webkit-text-fill-color: #6B6F99 !important; }
[data-baseweb="textarea"], [data-baseweb="input"], [data-baseweb="base-input"]
  { background: #FFFFFF !important; border: 2px solid var(--edge) !important; border-radius: 10px !important; }
[data-baseweb="textarea"]:focus-within, [data-baseweb="input"]:focus-within { border-color: var(--ink) !important; }
[data-baseweb="select"] > div { background: #FFFFFF !important; border: 2px solid var(--edge) !important; border-radius: 10px !important; }
[data-baseweb="select"] div, [data-baseweb="select"] span, [data-baseweb="select"] input { color: var(--ink) !important; font-size: .98rem; }
[data-baseweb="select"] [data-baseweb="tag"] { background: var(--ink) !important; }
[data-baseweb="select"] [data-baseweb="tag"] span, [data-baseweb="select"] [data-baseweb="tag"] svg { color: #FFFFFF !important; fill: #FFFFFF !important; }
[data-baseweb="popover"] > div, [data-baseweb="popover"] ul, [data-baseweb="menu"] { background: #FFFFFF !important; }
[data-baseweb="popover"] li { background: #FFFFFF !important; }
[data-baseweb="popover"] li, [data-baseweb="popover"] li * { color: var(--ink) !important; font-size: .98rem; }
[data-baseweb="popover"] li:hover, [data-baseweb="popover"] li[aria-selected="true"] { background: var(--lav) !important; }
[data-testid="stTooltipContent"], [data-testid="stTooltipContent"] * { background: #FFFFFF !important; color: var(--ink) !important; font-size: .9rem; }
[data-testid="stSlider"] div { color: var(--ink); }

/* File uploader */
[data-testid="stFileUploaderDropzone"] { background: #FFFFFF !important; border: 2px dashed var(--edge) !important; border-radius: 12px !important; }
[data-testid="stFileUploader"] :is(span, small, p, div, label) { color: var(--ink) !important; }

/* ---------- Buttons ---------- */
[data-testid="stBaseButton-primary"], button[kind="primary"] {
  background: var(--mint) !important; border: 2px solid var(--mint) !important; color: #0B2E1A !important;
  border-radius: 10px !important; font-weight: 700 !important; padding: .55rem 1.3rem !important; box-shadow: 0 6px 16px rgba(92,214,138,.45); }
[data-testid="stBaseButton-primary"] p, button[kind="primary"] p { color: #0B2E1A !important; font-weight: 700 !important; font-size: 1rem !important; }
[data-testid="stBaseButton-primary"]:hover, button[kind="primary"]:hover { background: var(--mint-d) !important; border-color: var(--mint-d) !important; }
[data-testid="stBaseButton-secondary"], button[kind="secondary"] {
  background: #FFFFFF !important; border: 2px solid var(--ink) !important; color: var(--ink) !important;
  border-radius: 10px !important; font-weight: 600 !important; padding: .45rem 1.1rem !important; }
[data-testid="stBaseButton-secondary"] p, button[kind="secondary"] p { color: var(--ink) !important; font-weight: 600 !important; font-size: 1rem !important; }
[data-testid="stBaseButton-secondary"]:hover, button[kind="secondary"]:hover { background: var(--ink) !important; }
[data-testid="stBaseButton-secondary"]:hover p, button[kind="secondary"]:hover p { color: #FFFFFF !important; }
/* sidebar button: mint with dark text */
[data-testid="stSidebar"] [data-testid="stBaseButton-secondary"] { background: var(--mint) !important; border-color: var(--mint) !important; }
[data-testid="stSidebar"] [data-testid="stBaseButton-secondary"] p { color: #0B2E1A !important; }
[data-testid="stSidebar"] [data-testid="stBaseButton-secondary"]:hover { background: #FFFFFF !important; border-color: #FFFFFF !important; }
[data-testid="stSidebar"] [data-testid="stBaseButton-secondary"]:hover p { color: var(--ink) !important; }

/* ---------- Tabs ---------- */
button[data-baseweb="tab"] p { color: var(--muted) !important; font-size: 1rem !important; font-weight: 500; }
button[data-baseweb="tab"][aria-selected="true"] p { color: var(--ink) !important; font-weight: 700; }
[data-baseweb="tab-highlight"] { background: var(--mint) !important; height: 4px !important; border-radius: 4px; }
[data-baseweb="tab-border"] { background: var(--line) !important; }

/* ---------- Metrics (white KPI cards) ---------- */
[data-testid="stMetric"] { background: #FFFFFF; border: 1px solid var(--line); border-left: 6px solid var(--mint);
  border-radius: 14px; padding: .9rem 1rem; box-shadow: var(--shadow); }
[data-testid="stMetricLabel"], [data-testid="stMetricLabel"] * { color: var(--muted) !important; font-size: .92rem !important; font-weight: 500;
  white-space: normal !important; overflow: visible !important; text-overflow: clip !important; }
[data-testid="stMetricValue"], [data-testid="stMetricValue"] * { color: var(--ink) !important; font-size: 2rem !important; font-weight: 700; }

/* ---------- Expander, alerts, text blocks, tables ---------- */
[data-testid="stExpander"] { background: #FFFFFF; border: 1px solid var(--line) !important; border-radius: 14px; box-shadow: var(--shadow); }
[data-testid="stExpander"] summary, [data-testid="stExpander"] summary * { background: #FFFFFF; color: var(--ink) !important; font-weight: 600; font-size: 1rem; }

[data-testid="stAlert"] { background: var(--lav) !important; border: 1px solid #C3C8F2; border-radius: 12px; }
[data-testid="stAlert"] :is(p, span, div, li, strong) { color: var(--ink) !important; font-size: .98rem; }
[data-testid="stAlert"]:has([data-testid="stAlertContentSuccess"]) { background: #E4F7EC !important; border-color: #5CD68A; }
[data-testid="stAlert"]:has([data-testid="stAlertContentWarning"]) { background: #FFF3D6 !important; border-color: #E0A100; }
[data-testid="stAlert"]:has([data-testid="stAlertContentError"]) { background: #FDE7E5 !important; border-color: #D92D20; }
[data-testid="stAlert"]:has([data-testid="stAlertContentInfo"]) { background: #E8EDFF !important; border-color: #5C6FE0; }

[data-testid="stText"] { background: #FFFFFF; color: var(--ink) !important; border: 1px solid var(--line); border-radius: 12px;
  padding: 1rem 1.15rem; font-family: 'Roboto', system-ui, sans-serif !important; font-size: .98rem !important; line-height: 1.6;
  white-space: pre-wrap !important; box-shadow: var(--shadow); }

[data-testid="stTable"] table { width: 100%; border-collapse: separate; border-spacing: 0; border-radius: 12px; overflow: hidden; box-shadow: var(--shadow); }
[data-testid="stTable"] th { background: var(--ink) !important; color: #FFFFFF !important; font-weight: 600; font-size: .92rem; text-align: left; padding: .7rem .9rem; }
[data-testid="stTable"] td { background: #FFFFFF; color: var(--ink) !important; font-size: .93rem; line-height: 1.5; padding: .7rem .9rem; border-bottom: 1px solid #E3E5F5; }
[data-testid="stTable"] tbody tr:nth-child(even) td { background: #F7F8FF; }
[data-testid="stTable"] tbody th { background: var(--lav) !important; color: var(--ink) !important; }

[data-testid="stDataFrame"] { border: 1px solid var(--line); border-radius: 12px; overflow: hidden; box-shadow: var(--shadow); }

/* Form card on the first page (needs Streamlit with container keys; harmless otherwise) */
.st-key-formcard, [class*="st-key-chart_"] { background: #FFFFFF; border: 1px solid var(--line); border-radius: 18px; padding: 1.3rem 1.3rem 1.1rem; box-shadow: var(--shadow); }
</style>
"""
st.markdown(CSS, unsafe_allow_html=True)
esc = html.escape


# --------------------------------------------------------------------------
# Rendering helpers
# --------------------------------------------------------------------------
def hero(title: str, sub: str) -> None:
    st.markdown(f'<div class="vg-hero"><div class="vg-h1">{esc(title)}</div><div class="vg-h2">{esc(sub)}</div></div>',
                unsafe_allow_html=True)


def card(key: str):
    """White card container. Falls back to a plain container on older Streamlit versions."""
    try:
        return st.container(key=key)
    except TypeError:
        return st.container()


# --------------------------------------------------------------------------
# Plotly charts (dark text on white cards, brand colours)
# --------------------------------------------------------------------------
INK = "#17124F"
FONT = "Roboto, system-ui, sans-serif"
STATUS_CHART = {"APPROVED": "#5CD68A", "PENDING": "#FFC94D", "REJECTED": "#FF6B5E"}


def _layout(height: int, margin: dict) -> dict:
    return dict(height=height, margin=margin, paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                font=dict(family=FONT, size=14, color=INK),
                hoverlabel=dict(bgcolor=INK, font=dict(color="#FFFFFF", size=14, family=FONT)))


def show_chart(fig) -> None:
    cfg = {"displayModeBar": False}
    try:
        st.plotly_chart(fig, width="stretch", theme=None, config=cfg)
    except TypeError:  # older Streamlit
        st.plotly_chart(fig, use_container_width=True, theme=None, config=cfg)


def status_donut(counts: pd.Series) -> None:
    order = [x for x in ("APPROVED", "PENDING", "REJECTED") if int(counts.get(x, 0)) > 0]
    vals = [int(counts[x]) for x in order]
    fig = go.Figure(go.Pie(
        labels=order, values=vals, hole=0.62, sort=False, direction="clockwise", automargin=True,
        marker=dict(colors=[STATUS_CHART[x] for x in order], line=dict(color="#FFFFFF", width=4)),
        textinfo="label+value", textposition="outside", textfont=dict(size=14, color=INK),
        hovertemplate="%{label}: %{value} run(s) (%{percent})<extra></extra>"))
    fig.update_layout(**_layout(340, dict(l=50, r=50, t=30, b=30)), showlegend=False,
                      annotations=[dict(text=f"<b>{sum(vals)}</b><br><span style='font-size:15px'>runs</span>",
                                        x=0.5, y=0.5, showarrow=False, font=dict(size=30, color=INK, family=FONT))])
    show_chart(fig)


def issues_bar(cnt: Counter) -> None:
    items = cnt.most_common(8)[::-1]  # largest bar ends up on top
    labels = [k for k, _ in items]
    vals = [v for _, v in items]
    fig = go.Figure(go.Bar(
        x=vals, y=labels, orientation="h", text=vals, textposition="outside", cliponaxis=False,
        textfont=dict(size=14, color=INK),
        marker=dict(color=vals, cmin=0, cmax=max(vals), colorscale=[[0, "#9AA8F7"], [1, INK]], line=dict(width=0)),
        hovertemplate="%{y}: %{x} time(s)<extra></extra>"))
    fig.update_layout(**_layout(340, dict(l=10, r=30, t=10, b=10)), bargap=0.35)
    fig.update_xaxes(showgrid=True, gridcolor="#E3E5F5", zeroline=False, tickformat="d", range=[0, max(vals) * 1.2 + 0.5],
                     tickfont=dict(size=13, color=INK))
    fig.update_yaxes(showgrid=False, automargin=True, tickfont=dict(size=13, color=INK))
    try:
        fig.update_layout(barcornerradius=8)
    except Exception:
        pass
    show_chart(fig)


def stage_card(meta: dict, state: str = "pending", rec: dict | None = None) -> str:
    if rec:
        state = rec["status"]
        icon, color = SEV_UI.get(state, ("✓", "#4A4F7A"))
        meta_txt = f"{rec['ms']} ms"
    else:
        icon, color = {"pending": ("○", "#4A4F7A"), "running": ("◐", "#2F4BD8")}[state]
        meta_txt = "running..." if state == "running" else "waiting"
    rows = ""
    if rec:
        for f in rec["findings"]:
            fi, fc = SEV_UI[f["severity"]]
            det = f'<div class="fd">{esc(f["detail"])}</div>' if f.get("detail") else ""
            rows += f'<div class="f"><span class="fi" style="color:{fc}">{fi}</span><div>{esc(f["title"])}{det}</div></div>'
    return (f'<div class="stage st-{state}"><div class="sh"><span class="si" style="color:{color}">{icon}</span>'
            f'<span class="sn">{esc(meta["name"])}</span><span class="sm">{meta_txt}</span></div>'
            f'<div class="sd">{esc(meta["desc"])}</div>{rows}</div>')


def banner(status: str, headline: str, case_ref: str, run_id: int, risk_level: str, risk_score: int, escalate: bool, extra: str = "") -> None:
    bg, fg = STATUS_PILL[status]
    esc_txt = ", escalated to compliance" if escalate else ""
    st.markdown(
        f'<div class="banner"><span class="bs" style="background:{bg};color:{fg}">{status}</span>'
        f'<div class="bh">{esc(headline)}</div>'
        f'<div class="bm">Case {esc(case_ref)}, run #{run_id}, risk {risk_level} ({risk_score}/100){esc_txt}{esc(extra)}</div></div>',
        unsafe_allow_html=True)


def render_diff(diff: dict | None) -> None:
    if not diff:
        return
    st.markdown(f"**What changed since run #{diff['prior_run_id']}** (it was {diff['prior_status']})")
    c1, c2, c3 = st.columns(3)
    for col, key, label, icon in ((c1, "resolved", "Resolved", "✅"), (c2, "still_open", "Still open", "⚠️"), (c3, "new", "New issues", "🆕")):
        with col:
            st.markdown(f"**{label} ({len(diff[key])})**")
            for it in diff[key] or [{"title": "none"}]:
                st.markdown(f"{icon if diff[key] else ''} {it['title']}")


def render_comms(comms: dict) -> None:
    t1, t2 = st.tabs(["Message to vendor", "Summary for the reviewer"])
    with t1:
        if comms.get("vendor_email_source") == "llm":
            n = comms.get("attempts", 1)
            st.success(f"Written by AI ({comms['source'].replace('llm:', '')}), then checked by code before showing"
                       + (" (rewritten once after a failed check)." if n == 2 else "."))
        else:
            st.warning("Fallback text, not AI-written. " + comms.get("note", ""))
        st.markdown(f"**Subject:** {comms['vendor_email']['subject']}")
        st.text(comms["vendor_email"]["body"])
        st.caption("Nothing is sent automatically. A person releases the message." + (f" {comms['note']}" if comms.get("vendor_email_source") == "llm" and comms.get("note") else ""))
    with t2:
        st.caption("Written by AI." if comms.get("summary_source") == "llm" else "Fallback text, not AI-written.")
        st.text(comms["internal_summary"])


def render_result(final: dict, show_stages: bool = False) -> None:
    d = final["decision"]
    banner(d["status"], d["headline"], final["case_ref"], final["run_id"], d["risk_level"], d["risk_score"], d["escalate"],
           f", {final['duration_ms']} ms end to end")
    st.markdown("**Why**")
    if d["reasons"]:
        for r in d["reasons"]:
            st.markdown(f"- {r}")
    st.markdown(f"- {d['passed_checks']} check(s) passed")
    st.markdown(f"**Next step:** {d['next_action']}")
    render_diff(final.get("diff"))
    render_comms(final["comms"])
    if show_stages:
        for rec in final["stages"]:
            st.markdown(stage_card({"name": rec["name"], "desc": rec["desc"]}, rec=rec), unsafe_allow_html=True)


def open_run(run_id: int) -> None:  # on_click callback: runs before the next script run
    st.session_state["sel_run"] = run_id
    st.session_state["nav"] = PAGES[2]


# --------------------------------------------------------------------------
# Page 1: verify a vendor (live run view)
# --------------------------------------------------------------------------
def page_run() -> None:
    hero("Verify a vendor submission",
         "Pick a sample or paste your own JSON. Watch each check run, then read the decision and the message to the vendor.")
    left, right = st.columns([5, 7], gap="large")
    with left:
        with card("formcard"):
            ids = [s["id"] for s in samples.SAMPLES]
            sid = st.selectbox("Sample submission", ids, format_func=lambda i: f"{samples.BY_ID[i]['kind']}: {samples.BY_ID[i]['title']}")
            s = samples.BY_ID[sid]
            up = st.file_uploader("Or upload a submission (.json)", type=["json"])
            if up is not None:
                # An uploaded file replaces the sample: show ITS content in the editor.
                base_text = up.getvalue().decode("utf-8", errors="replace")
                area_key = f"txt_up_{getattr(up, 'file_id', None) or up.name + str(up.size)}"
                st.caption(f"Using your uploaded file: **{up.name}**. Remove it (the x) to go back to the sample.")
            else:
                base_text = json.dumps(s["data"], indent=2, ensure_ascii=False)
                area_key = f"txt_{sid}"
                st.caption(s["note"])
                st.caption(f"Expected outcome: **{s['expected']}**")
            text = st.text_area("Submission (editable JSON)", value=base_text, height=360, key=area_key)
            prov = llm.provider()
            use_llm = st.checkbox("Use AI to write the vendor message", value=bool(prov), disabled=not prov,
                                  help="Needs GEMINI_API_KEY (or ANTHROPIC / OPENAI). Decisions never depend on the AI.")
            if not prov:
                st.warning("No AI key found, so vendor messages will be plain fallback text. Add GEMINI_API_KEY to .streamlit/secrets.toml and restart.")
            delay = st.slider("Pace (seconds per stage)", 0.0, 1.5, 0.5, 0.1, help="Slow it down for demos; set to 0 for speed.")
            go = st.button("Run verification", type="primary")

    with right:
        if go:
            try:
                sub = json.loads(text)
                if not isinstance(sub, dict):
                    raise ValueError("top level must be a JSON object")
            except Exception as e:
                st.error(f"That is not valid JSON: {e}. Fix the syntax and run again.")
                return
            slots = {m["key"]: st.empty() for m in engine.STAGES}
            for m in engine.STAGES:
                slots[m["key"]].markdown(stage_card(m), unsafe_allow_html=True)
            final = None
            for ev in engine.run_pipeline(sub, use_llm=use_llm, source="ui"):
                if ev["type"] == "stage_start":
                    slots[ev["stage"]["key"]].markdown(stage_card(ev["stage"], "running"), unsafe_allow_html=True)
                    time.sleep(delay)
                elif ev["type"] == "stage_done":
                    slots[ev["stage"]["key"]].markdown(stage_card(ev["stage"], rec=ev), unsafe_allow_html=True)
                else:
                    final = ev
            st.session_state["last"] = final
            render_result(final)
            st.button("Open full run details", on_click=open_run, args=(final["run_id"],), key="open_after_run")
        elif st.session_state.get("last"):
            render_result(st.session_state["last"], show_stages=True)
            st.button("Open full run details", on_click=open_run, args=(st.session_state["last"]["run_id"],), key="open_last")
        else:
            st.info("Nothing has run yet. Choose a sample on the left and press Run verification.")


# --------------------------------------------------------------------------
# Page 2: dashboard
# --------------------------------------------------------------------------
def run_all_samples() -> list[dict]:
    db.reset(samples.SEED_VENDORS)
    rows = []
    bar = st.progress(0.0)
    for i, s in enumerate(samples.SAMPLES):
        final = [e for e in engine.run_pipeline(s["data"], use_llm=False, source="self-test") if e["type"] == "final"][0]
        rows.append({"Sample": s["title"], "Expected": s["expected"], "Got": final["decision"]["status"],
                     "Match": "✅" if final["decision"]["status"] == s["expected"] else "❌"})
        bar.progress((i + 1) / len(samples.SAMPLES))
    return rows


def page_dashboard() -> None:
    hero("Dashboard", "Every run, its status, and where the time goes.")
    with st.expander("Demo data and self-test"):
        st.write("Clears all runs, restores the three seeded vendors, then runs every sample and compares the result with the expected outcome.")
        if st.button("Reset and run all samples"):
            rows = run_all_samples()
            st.session_state.pop("last", None)
            st.dataframe(pd.DataFrame(rows), hide_index=True)
            st.success(f"{sum(r['Match'] == '✅' for r in rows)} of {len(rows)} samples gave the expected outcome.")
    runs = db.list_runs()
    if not runs:
        st.info("No runs yet. Run a submission on the first page, or use the self-test above to load all samples.")
        return
    df = pd.DataFrame([{
        "Run": r["id"], "Case": r["case_ref"], "Vendor": r["vendor_name"], "Country": r["country"],
        "System decision": r["status"], "Current status": r["final_status"],
        "Risk": f"{r['risk_level']} ({r['risk_score']})", "Escalated": "yes" if r["escalate"] else "",
        "Time (ms)": r["duration_ms"], "Created (UTC)": r["created_at"]} for r in runs])
    n = len(df)
    k = st.columns(6)
    k[0].metric("Runs", n)
    k[1].metric("Approved", int((df["Current status"] == "APPROVED").sum()))
    k[2].metric("Pending", int((df["Current status"] == "PENDING").sum()))
    k[3].metric("Rejected", int((df["Current status"] == "REJECTED").sum()))
    k[4].metric("Escalated", int((df["Escalated"] == "yes").sum()))
    k[5].metric("Analyst hours saved", f"{n * MANUAL_MINUTES / 60:.1f}", help=f"Assumes {MANUAL_MINUTES} minutes of manual review per vendor.")
    c1, c2 = st.columns(2, gap="large")
    with c1:
        with card("chart_status"):
            st.markdown("**Runs by status**")
            counts = df["Current status"].value_counts()
            if HAS_PLOTLY:
                status_donut(counts)
            else:
                st.bar_chart(counts, color="#17124F")
    with c2:
        with card("chart_issues"):
            st.markdown("**Most common blocking issues**")
            cnt = Counter()
            for r in runs:
                for f in r["findings"]:
                    if engine.SEV_RANK[f["severity"]] >= 2 and f["stage"] != "decision":
                        cnt[f["code"].split(":")[0].replace("_", " ").title()] += 1
            if cnt:
                if HAS_PLOTLY:
                    issues_bar(cnt)
                else:
                    st.bar_chart(pd.Series(dict(cnt.most_common(8))), color="#2F4BD8")
            else:
                st.caption("No blocking issues yet.")
    st.markdown("**All runs**")
    f1, f2, f3 = st.columns([3, 3, 4])
    stat = f1.multiselect("Status", ["APPROVED", "PENDING", "REJECTED"])
    ctry = f2.multiselect("Country", sorted(df["Country"].unique()))
    q = f3.text_input("Search vendor or case")
    view = df
    if stat:
        view = view[view["Current status"].isin(stat)]
    if ctry:
        view = view[view["Country"].isin(ctry)]
    if q:
        view = view[view["Vendor"].str.contains(q, case=False, na=False) | view["Case"].str.contains(q, case=False, na=False)]
    st.dataframe(view, hide_index=True)
    if len(view):
        o1, o2 = st.columns([4, 1])
        pick = o1.selectbox("Open a run", list(view["Run"]), format_func=lambda i: f"#{i}: {df.loc[df['Run'] == i, 'Vendor'].iloc[0]}")
        o2.write("")
        o2.button("Open", on_click=open_run, args=(pick,), key="dash_open")


# --------------------------------------------------------------------------
# Page 3: run details (+ human review)
# --------------------------------------------------------------------------
def page_details() -> None:
    hero("Run details", "The full record: every check, the reasoning, the messages, the audit trail.")
    runs = db.list_runs()
    if not runs:
        st.info("No runs yet.")
        return
    ids = [r["id"] for r in runs]
    if st.session_state.get("sel_run") not in ids:
        st.session_state["sel_run"] = ids[0]
    names = {r["id"]: f"#{r['id']}: {r['vendor_name'] or 'unnamed'} ({r['final_status']})" for r in runs}
    rid = st.selectbox("Run", ids, key="sel_run", format_func=lambda i: names[i])
    r = db.get_run(rid)
    d = r["decision"]
    banner(r["final_status"], d["headline"] if r["final_status"] == r["status"] else f"{d['headline']} (system decision: {r['status']}, changed by {r['reviewed_by']})",
           r["case_ref"], r["id"], r["risk_level"], r["risk_score"], bool(r["escalate"]))
    if r.get("previous_run_id"):
        st.caption(f"This is a resubmission. Previous run: #{r['previous_run_id']}.")

    t1, t2, t3, t4, t5 = st.tabs(["Pipeline", "Reasoning and messages", "Audit trail", "Submission", "Human review"])
    with t1:
        for rec in r["stages"]:
            st.markdown(stage_card({"name": rec["name"], "desc": rec["desc"]}, rec=rec), unsafe_allow_html=True)
    with t2:
        for x in d["reasons"] or ["No issues found."]:
            st.markdown(f"- {x}")
        st.markdown(f"- {d['passed_checks']} check(s) passed")
        st.markdown(f"**Next step:** {d['next_action']}")
        render_diff(r.get("diff"))
        render_comms(r["comms"])
    with t3:
        audit_rows = db.audit_for(rid)
        if audit_rows:
            st.dataframe(pd.DataFrame(audit_rows)[["ts", "actor", "action", "detail"]], hide_index=True)
        else:
            st.caption("No audit entries.")
    with t4:
        st.json(r["submission"])
        st.download_button("Download full run as JSON", data=json.dumps(r, indent=2, default=str), file_name=f"run_{rid}.json", mime="application/json")
    with t5:
        if r["reviewed_by"]:
            st.success(f"Reviewed by {r['reviewed_by']}: {r['review_note']}")
        st.write("A person can overrule the system. Every override is written to the audit trail.")
        if r["escalate"]:
            st.warning("This case was escalated to compliance. Approving it overrides a compliance flag.")
        who = st.text_input("Your name", key=f"who_{rid}")
        why = st.text_area("Reason (required)", key=f"why_{rid}")
        signoff = st.checkbox("I have compliance sign-off for this override", key=f"so_{rid}") if r["escalate"] else True
        b1, b2, b3 = st.columns(3)
        new = None
        if b1.button("Approve manually", key=f"ap_{rid}"):
            new = "APPROVED"
        if b2.button("Keep pending", key=f"pe_{rid}"):
            new = "PENDING"
        if b3.button("Confirm rejection", key=f"rj_{rid}"):
            new = "REJECTED"
        if new:
            if not who.strip() or not why.strip():
                st.error("Enter your name and a reason before changing a status.")
            elif new == "APPROVED" and not signoff:
                st.error("Tick the compliance sign-off box to approve an escalated case.")
            else:
                db.apply_review(rid, who.strip(), new, why.strip())
                if new == "APPROVED" and r["final_status"] != "APPROVED":
                    code = db.add_vendor(engine.vendor_record(r["submission"], r["case_ref"]))
                    db.audit(rid, who.strip(), "vendor_created", f"vendor code {code}")
                st.rerun()


# --------------------------------------------------------------------------
# Page 4: rules and assumptions
# --------------------------------------------------------------------------
def page_rules() -> None:
    hero("Rules and assumptions", "What the system checks, what it decides, and what it deliberately does not.")
    st.markdown("### How a decision is made")
    st.markdown("Every check produces a finding with a severity. The worst severity decides the outcome:")
    st.table(pd.DataFrame([
        ["Pass / info", "Nothing", "Check succeeded"],
        ["Warn", "Noted. Three or more together force a human look", "Free email domain, currency differs from bank, explained foreign bank"],
        ["Review", "PENDING (internal)", "Unsupported country, a check crashed"],
        ["Fix", "PENDING, message sent to vendor", "Missing field, bad checksum, wrong document, unproven trading name"],
        ["Reject", "REJECTED", "Vendor already onboarded"],
        ["Critical", "REJECTED and escalated to compliance", "Bank account unrelated to vendor, bank account reused by another vendor, restricted country, look-alike characters"],
    ], columns=["Severity", "Outcome", "Examples"]))
    st.markdown("### Where AI is used, and where it is not")
    st.markdown("- **Code decides** everything with an exact answer: formats, checksums (GSTIN, IBAN mod-97, ABA routing), name similarity, duplicates, the final status.\n"
                "- **The AI writes the words**: the vendor message is written from scratch each time (no fixed template) and so is the reviewer summary.\n"
                "- **Code checks every AI draft**: case reference present, no forbidden wording, no invented links or contacts, every requested item covered, sensible length. A failed draft is sent back to the AI once with the exact problems.\n"
                "- **For suspicious cases the AI is told nothing about why**, only that we cannot proceed. It cannot leak what it never saw.\n"
                "- **Fallback text** appears only if the AI is unavailable or fails twice, and it is labelled as fallback.\n"
                "- **Document reading is simulated** by the `documents[].extracted` field. In production this is the OCR / vision-model step.")
    st.markdown("### Thresholds")
    st.markdown(f"- Bank holder vs legal name: **{engine.MATCH}%+** is a match, **{engine.NEAR}-{engine.MATCH}%** asks for a bank letter, **below {engine.NEAR}%** is critical unless a trading name or sole-proprietor owner explains it.\n"
                "- Names are compared after removing case, punctuation, legal suffixes (Pvt, Ltd, LLC...) and word order.")
    st.markdown("### Country rules")
    st.table(pd.DataFrame([[c, v["name"], v["tax_label"], {"ifsc": "IFSC + account", "routing": "Routing + account", "iban": "IBAN"}[v["scheme"]],
                            ", ".join(engine.DOC_LABELS[x] for x in v["docs"])] for c, v in engine.COUNTRIES.items()],
                         columns=["Code", "Country", "Tax ID", "Bank details", "Required documents"]))
    st.markdown("### Assumptions")
    st.markdown("1. Submissions arrive as structured data (form or JSON). Document contents come as extracted fields.\n"
                "2. A vendor is identified across resubmissions by a case reference.\n"
                "3. The vendor master is the list of vendors this system approved, plus three seeded vendors.\n"
                "4. The sanctions list and restricted countries are a small demo list, not real screening.\n"
                f"5. Analyst time saved assumes {MANUAL_MINUTES} minutes of manual review per vendor.\n"
                "6. Nothing is ever sent. Messages are drafts for a person to release.")
    st.markdown("### Not built yet")
    st.markdown("Real OCR / document upload, live sanctions and registry lookups (GST portal, Companies House), email sending and inbox ingestion, ERP write-back, user accounts, more countries.")


# --------------------------------------------------------------------------
def main() -> None:
    with st.sidebar:
        st.markdown('<div class="vg-brand">VendorGate.<span class="vg-badge">AI</span></div>', unsafe_allow_html=True)
        st.caption("Vendor onboarding verification")
        st.radio("Navigate", PAGES, key="nav", label_visibility="collapsed")
        st.divider()
        prov = llm.provider()
        st.caption(f"Message drafting: {'LLM (' + prov + ')' if prov else 'templates (no API key set)'}")
        if st.button("Reset demo data"):
            db.reset(samples.SEED_VENDORS)
            st.session_state.pop("last", None)
            st.rerun()
    {PAGES[0]: page_run, PAGES[1]: page_dashboard, PAGES[2]: page_details, PAGES[3]: page_rules}[st.session_state["nav"]]()


main()
