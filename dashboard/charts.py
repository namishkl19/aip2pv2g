import plotly.graph_objects as go
import streamlit as st
import pandas as pd

def render_live_charts(history_df: pd.DataFrame):
    st.subheader("LIVE MEASUREMENT CHARTS")
    
    if history_df.empty or len(history_df) < 2:
        st.info("Waiting for more data to generate charts...")
        return
        
    # Relative time for x-axis
    history_df['time_rel'] = history_df['timestamp'] - history_df['timestamp'].iloc[0]
    
    col1, col2 = st.columns(2)
    
    with col1:
        fig_soc = go.Figure()
        fig_soc.add_trace(go.Scatter(x=history_df['time_rel'], y=history_df['ev1_soc'], name="EV1 SOC", line=dict(color='blue')))
        fig_soc.add_trace(go.Scatter(x=history_df['time_rel'], y=history_df['ev2_soc'], name="EV2 SOC", line=dict(color='green')))
        fig_soc.update_layout(title="SOC vs Time (%)", margin=dict(l=20, r=20, t=40, b=20), height=300)
        st.plotly_chart(fig_soc, use_container_width=True)
        
        fig_power = go.Figure()
        fig_power.add_trace(go.Scatter(x=history_df['time_rel'], y=history_df['ev1_power'], name="EV1 Power", line=dict(color='blue')))
        fig_power.add_trace(go.Scatter(x=history_df['time_rel'], y=history_df['ev2_power'], name="EV2 Power", line=dict(color='green')))
        fig_power.update_layout(title="Power vs Time (W)", margin=dict(l=20, r=20, t=40, b=20), height=300)
        st.plotly_chart(fig_power, use_container_width=True)
        
    with col2:
        fig_current = go.Figure()
        fig_current.add_trace(go.Scatter(x=history_df['time_rel'], y=history_df['ev1_current'], name="EV1 Current", line=dict(color='blue')))
        fig_current.add_trace(go.Scatter(x=history_df['time_rel'], y=history_df['ev2_current'], name="EV2 Current", line=dict(color='green')))
        fig_current.update_layout(title="Current vs Time (A)", margin=dict(l=20, r=20, t=40, b=20), height=300)
        st.plotly_chart(fig_current, use_container_width=True)
