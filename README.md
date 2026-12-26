# 🦾 Neural Commander | Institutional Alpha Terminal

An institutional-grade USTEC (Nasdaq 100) trading terminal featuring a professional Fintech dashboard, real-time VSA (Volume Spread Analysis), SMT Divergence tracking, and a bidirectional remote-control bridge.

> [!IMPORTANT]
> **Technical Deep Dive:** For a full breakdown of the institutional logic (ORB, AMD, SMT) and engineering architecture, view the [Institutional Portfolio Walkthrough](./walkthrough.md).

## 🚀 Features
- **Neural Dashboard**: Real-time 3D telemetry with TradingView integration.
- **Institutional Logic**: Built-in News Filter, AMD (Accumulation-Manipulation-Distribution) scanner, and Silver Bullet logic.
- **Risk Management**: Dynamic lot sizing and "Double-Touch" market execution to bypass broker restrictions.
- **Remote Control**: Start/Stop the bot or execute manual BUY/EXIT commands directly from the web interface.

---

## 🛠️ Environment Setup

### 1. Requirements
- **Windows OS** (Required for MetaTrader 5 Python API).
- **Python 3.10+**
- **MetaTrader 5 Terminal** (Logged into your broker).

### 2. Installation
Open your terminal in the project folder and run:
```powershell
# Create virtual environment
python -m venv venv

# Activate environment
.\venv\Scripts\activate

# Install dependencies
pip install MetaTrader5 pandas numpy requests websocket-client fastapi uvicorn
```

---

## 📊 MetaTrader 5 Configuration

To allow the bot to execute trades, you **must** configure your MT5 terminal:
1. **Allow Algo Trading**: Click the "Algo Trading" button at the top of MT5 (ensure it is **Green**).
2. **Tools > Options > Expert Advisors**:
   - Check "Allow Algorithmic Trading".
   - Check "Allow DLL imports".
   - Check "Allow WebRequest for listed URL" and add `https://nfs.faireconomy.media` (for the News Filter).

---

## 🔔 Discord Webhook Integration

The bot sends "High Conviction" trade alerts and news blackout warnings to Discord.

### How to set up:
1. Open your Discord server and go to **Server Settings > Integrations > Webhooks**.
2. Click **New Webhook**, name it "Neural Commander", and copy the **Webhook URL**.
3. Open `SMT_Improved_V1.4.py` and find line 26:
   ```python
   DISCORD_WEBHOOK_URL = "PASTE_YOUR_LINK_HERE"
   ```

---

## 🏃 How to Run
1. **Start the Bridge**: Run `python bridge.py` (This hosts the dashboard at `http://localhost:8000`).
2. **Start the Bot**: Run `python SMT_Improved_V1.4.py`.
3. **Open Dashboard**: Visit `http://localhost:8000` in your browser.

---

## ⚠️ Disclaimer
Trading involves significant risk. This bot is for educational and institutional research purposes. Always test on a Demo account before going live.

## Project guide

[Project brief](PRD.md) · [Run locally](docs/RUNBOOK.md) · [Architecture](docs/ARCHITECTURE.md) · [Review status](PROJECT_STATUS.md)

![Review strategy → Inspect bridge → Read dashboard](docs/media/workflow.png)
