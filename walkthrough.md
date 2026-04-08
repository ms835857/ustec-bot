# 🏛️ Institutional Portfolio: Neural Commander V1.4

> [!NOTE]
> This document provides a deep-technical dive into the architecture and strategic logic of the Neural Commander trading system. It is designed to demonstrate full-stack engineering proficiency and institutional finance knowledge.

![Alpha Terminal Dashboard](./docs/images/dashboard_capture.png)

## 🎯 Executive Summary
Neural Commander is an aggressive, buy-only algorithmic trading system designed for the **USTEC (Nasdaq 100)**. It replaces traditional retail indicators with institutional logic: **Liquidity Sweeps**, **Volume Profile POCs**, and **Inter-market Divergence**.

---

## 🧠 Strategic Pillars

### 1. Opening Range Breakout (ORB)
The bot captures volatility during the first 15 minutes of the New York session (14:30 - 14:45 UTC). Unlike retail systems, it requires a **130% Volume Spike** to confirm that institutional "Big Hands" are participating in the move.

### 2. SMT (Smart Money Technique)
By cross-referencing **USTEC** against **US500**, the bot detects "cracks in correlation." 
- If US500 makes a lower low but USTEC fails to do so, the bot flags a **Bullish SMT Divergence**, signaling a high-probability reversal.

### 3. AMD (Accumulation-Manipulation-Distribution)
The bot identifies Asian Session ranges (Accumulation) and waits for a "Stop Raid" (Manipulation) below the Asian low before entering a long position into the New York session (Distribution).

---

## ⚙️ Technical Engineering

### 🛰️ The Neural Bridge (Full-Stack)
Built with **FastAPI** and **WebSockets**, the Bridge serves as a bidirectional gateway between the Python core and the UHD matte-finish dashboard.
- **Instant Execution**: Dashboard commands bypass standard latency to hit the MT5 API in milliseconds.
- **Live Telemetry**: A JSON-based "Heartbeat" publishes price, confidence, and VSA state every 5 seconds.

### 🛡️ "Double-Touch" Execution Strategy
To resolve the common **MT5 Error 10027 (Invalid Fill)**, I engineered a two-step execution protocol:
1. **Entry Order**: Market entry without SL/TP to ensure broker acceptance.
2. **Protection Tag**: Immediate modification request to apply Stop Loss and ATR-based Dynamic Take Profit.

### 🕰️ News Blackout Watchdog
An automated service that fetches high-impact USD events from ForexFactory. It automatically pauses the "Neural Engine" 30 minutes before and after events like **FOMC** or **CPI** to avoid slippage and extreme volatility.

---

## 🛠️ Tech Stack
- **Language**: Python 3.10+
- **Backend API**: FastAPI (Uvicorn)
- **Frontend**: HTML5, Vanilla CSS, Tailwind, Three.js (3D Core)
- **Database Architecture**: Real-time JSON State Management
- **API Integration**: MetaTrader 5 (Institutional Python API)

---

## 👨‍💻 Developer Notes
This project demonstrates the ability to translate complex financial market theory into robust, low-latency code. It prioritizes **Risk Management** (Dynamic ATR-based SL) and **Operational Visibility** through the UHD Dashboard.

---
*Created by [Your Name/Handle] — Institutional Alpha Systems*
