"""Sample-data notice shown at the top of every RevIQ page."""
from __future__ import annotations

import streamlit as st

_HTML = """
<div style="background:#fff4d6;border:2px solid #c98a00;border-radius:8px;
            padding:14px 18px;margin:0 0 18px 0;text-align:center;">
  <div style="font-size:1.45rem;font-weight:800;color:#191919;line-height:1.3;">
    ⚠ SAMPLE DATA ONLY: this dashboard uses synthetic, made-up data.
  </div>
  <div style="font-size:1.05rem;font-weight:700;color:#191919;margin-top:4px;">
    No real company, customer, employee or financial data is used.
  </div>
</div>
"""


def sample_data_banner() -> None:
    st.markdown(_HTML, unsafe_allow_html=True)
