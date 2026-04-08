import MetaTrader5 as mt5
import pandas as pd
import numpy as np
import time
import math
import csv
import os
import json
import requests
import threading
import websocket # pip install websocket-client
from datetime import datetime, timedelta, timezone

# --- MASTER CONFIGURATION (AGGRESSIVE BUY-ONLY USTEC) ---
SYMBOL = "USTEC"
CORR_SYMBOL = "US500"  
RISK_PERCENT = 0.5              # Reduced for higher frequency
MAX_SPREAD = 5.0                # Widen for more opportunities
MIN_ATR = 8.0                   # Lower floor
MAX_ATR = 120.0                 # Higher ceiling for vol trading
MAX_DAILY_TRADES = 100            # Cap total exposure
COOLDOWN_AFTER_LOSS_MIN = 5     # Minutes to pause after losing trade

MAGIC_NUMBER = 9991             # Unique ID for this specific bot instance

DISCORD_WEBHOOK_URL = "https://discord.com/api/webhooks/1486668658313793576/olmkbkVA8nNfzKNnYR0vq1h6mrvfL-_iZ4ZE-fC1ConD7DhsK4WSydF3RwPltqxBs232"

# --- NEWS FILTER CONFIGURATION (V1.4 NEW) ---
NEWS_FILTER_ENABLED = True
NEWS_BUFFER_BEFORE_MIN = 30       # Minutes to pause BEFORE high-impact event
NEWS_BUFFER_AFTER_MIN = 30        # Minutes to pause AFTER high-impact event
NEWS_CHECK_INTERVAL_HOURS = 6     # How often to refresh the news calendar
NEWS_API_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"  # ForexFactory JSON feed

# --- DASHBOARD CONFIGURATION (V1.4 NEW) ---
DASHBOARD_ENABLED = True
DASHBOARD_URL = "http://localhost:8000/update"
COMMAND_CENTER_PORT = 8000

# --- EXPANDED TRADING WINDOWS (UTC Hours - Adjust for your broker) ---
TRADING_WINDOWS = {
    "ASIA_OPEN": (0, 6),
    "LONDON_AM": (6, 12),
    "LONDON_PM": (12, 16),      # 12:00-16:00 UTC - London momentum
    "NY_OPEN": (14, 17),        # 14:00-17:00 UTC - NY volatility (BEST)
    "NY_AM": (15, 19),          # 15:00-19:00 UTC - NY morning
    "LUNCH": (17, 19),          # 17:00-19:00 UTC - Optional, lower quality
    "NY_PM": (19, 23),          # 19:00-22:00 UTC - NY afternoon trend
}
PRE_MARKET_START_HOUR = 13      # 1 PM UTC (9 AM EST)
PRE_MARKET_END_HOUR = 15        # 3 PM UTC (11 AM EST)

# --- GLOBAL STATE ---
daily_stats = {
    "date": datetime.now().date(),
    "trade_count": 0,
    "last_trade_profit": 0.0,
    "consecutive_losses": 0
}

# --- NEWS FILTER STATE (V1.4 NEW) ---
news_state = {
    "events": [],                # List of parsed high-impact USD events
    "last_fetch_time": None,     # When we last fetched the calendar
    "last_blackout_event": None, # Name of last event we alerted about (avoid repeat alerts)
    "blackout_notified": False,  # Whether we sent Discord alert for current blackout
}

# --- REMOTE CONTROL STATE (V1.4 NEW) ---
GLOBAL_TRADING_ENABLED = True
BOT_CMD_URL = "ws://localhost:8000/bot-ws"

# --- SESSION TRACKER ---
# Stores session ranges for Asia, ORB, Prior Day data, VWAP tracking, and AMD data
session_data = {
    "date": datetime.now().date(),
    "asia_high": None,
    "asia_low": None,
    "orb_high": None,
    "orb_low": None,
    "orb_established": False,
    "vwap": None,
    "prior_close": None,
    "prior_high": None,
    "prior_low": None,
    "gap_analyzed": False,
    "gap_size": None,
    "gap_direction": None,
    "minutes_below_vwap": 0,
    "reclaim_fired_today": False,
    "last_vwap_check": None,
    "was_below_vwap": False,
    "amd_fired_today": False,
    "amd_sweep_low": None,
    "amd_sweep_high": None,
    "amd_sweep_detected": False,
    "amd_in_sweep_phase": False
}

# Session time boundaries (UTC)
ASIA_START_HOUR = 0
ASIA_END_HOUR = 6
ORB_START_HOUR = 14
ORB_START_MINUTE = 30
ORB_END_HOUR = 14
ORB_END_MINUTE = 45
NY_VWAP_RESET_HOUR = 14  # VWAP resets at NY open

# --- NEWS FILTER FUNCTIONS (V1.4 NEW) ---
def fetch_economic_calendar():
    """
    Fetches this week's economic calendar from ForexFactory JSON feed.
    Filters for HIGH impact USD events only.
    Caches results and refreshes every NEWS_CHECK_INTERVAL_HOURS.
    """
    global news_state
    
    if not NEWS_FILTER_ENABLED:
        return
    
    now = datetime.now(timezone.utc)
    
    # Check if we need to refresh
    if (news_state["last_fetch_time"] is not None and 
        (now - news_state["last_fetch_time"]).total_seconds() < NEWS_CHECK_INTERVAL_HOURS * 3600):
        return  # Cache is still fresh
    
    try:
        print("\n[NEWS] Fetching economic calendar...")
        response = requests.get(NEWS_API_URL, timeout=10)
        response.raise_for_status()
        
        all_events = response.json()
        
        # Filter: HIGH impact + USD country only
        high_impact_usd = []
        for event in all_events:
            if (event.get("impact") == "High" and 
                event.get("country") == "USD" and
                event.get("date")):
                
                try:
                    # Parse the ISO date string (e.g., "2026-04-10T08:30:00-04:00")
                    event_time = datetime.fromisoformat(event["date"])
                    # Convert to UTC
                    event_time_utc = event_time.astimezone(timezone.utc)
                    
                    high_impact_usd.append({
                        "title": event.get("title", "Unknown Event"),
                        "time_utc": event_time_utc,
                        "forecast": event.get("forecast", ""),
                        "previous": event.get("previous", ""),
                    })
                except (ValueError, TypeError) as e:
                    print(f"[NEWS] Failed to parse event date: {event.get('title')} - {e}")
                    continue
        
        news_state["events"] = high_impact_usd
        news_state["last_fetch_time"] = now
        
        # Log upcoming events
        upcoming = [e for e in high_impact_usd if e["time_utc"] > now]
        if upcoming:
            print(f"[NEWS] Loaded {len(upcoming)} upcoming HIGH-impact USD events:")
            for evt in upcoming[:5]:  # Show next 5
                time_str = evt["time_utc"].strftime("%a %b %d %H:%M UTC")
                print(f"   📰 {evt['title']} — {time_str}")
        else:
            print("[NEWS] No upcoming high-impact USD events this week.")
            
    except requests.exceptions.RequestException as e:
        print(f"[NEWS] ⚠️ Failed to fetch calendar (fail-open, trading continues): {e}")
        news_state["last_fetch_time"] = now  # Don't retry immediately
    except (json.JSONDecodeError, KeyError) as e:
        print(f"[NEWS] ⚠️ Failed to parse calendar data: {e}")
        news_state["last_fetch_time"] = now


def is_in_news_blackout():
    """
    Checks if the current time falls within a news blackout window.
    Returns: (is_blocked, event_title, minutes_until_event, seconds_until_blackout_ends)
    
    Blackout window: [event_time - BUFFER_BEFORE] to [event_time + BUFFER_AFTER]
    """
    global news_state
    
    if not NEWS_FILTER_ENABLED or not news_state["events"]:
        return False, None, 0, 0
    
    now = datetime.now(timezone.utc)
    
    for event in news_state["events"]:
        event_time = event["time_utc"]
        
        blackout_start = event_time - timedelta(minutes=NEWS_BUFFER_BEFORE_MIN)
        blackout_end = event_time + timedelta(minutes=NEWS_BUFFER_AFTER_MIN)
        
        if blackout_start <= now <= blackout_end:
            minutes_until_event = (event_time - now).total_seconds() / 60.0
            seconds_until_end = (blackout_end - now).total_seconds()
            return True, event["title"], minutes_until_event, max(0, seconds_until_end)
    
    # Also check: is the NEXT event within 60 minutes? (for logging)
    for event in news_state["events"]:
        event_time = event["time_utc"]
        minutes_away = (event_time - now).total_seconds() / 60.0
        if 0 < minutes_away <= 60:
            # Not blocked yet, but warn
            return False, event["title"], minutes_away, 0
    
    return False, None, 0, 0


#-----Notification Setting -------
def send_discord_notification(title, description, color=0x00FF00):
    """Sends a formatted embed message to Discord."""
    if not DISCORD_WEBHOOK_URL or "YOUR/WEBHOOK/URL/HERE" in DISCORD_WEBHOOK_URL:
        return # Skip if URL isn't set
        
    data = {
        "embeds": [
            {
                "title": title,
                "description": description,
                "color": color,
                "timestamp": datetime.now(timezone.utc).isoformat()
            }
        ]
    }
    
    try:
        requests.post(DISCORD_WEBHOOK_URL, json=data)
    except Exception as e:
        print(f"[!] Failed to send Discord notification: {e}")

# --- DASHBOARD EMITTER (V1.4 NEW) ---
def broadcast_state(status="SCANNING", confidence=50, smt="NEUTRAL", vsa=None, news_info=None):
    """
    Universal Telemetry Engine: Sends current bot state to the dashboard.
    Supports flex-arguments from various strategy scanners.
    """
    if not DASHBOARD_ENABLED:
        return
        
    try:
        active_trade = None
        # Use safe check for positions
        all_positions, _ = safe_mt5_call(mt5.positions_get, symbol=SYMBOL, magic=MAGIC_NUMBER)
        if all_positions:
            p = all_positions[0]
            active_trade = {
                "ticket": p.ticket,
                "profit": float(p.profit) if p.profit is not None else 0.0,
                "volume": float(p.volume) if p.volume is not None else 0.0,
                "entry_price": float(p.price_open) if p.price_open is not None else 0.0
            }

        tick = mt5.symbol_info_tick(SYMBOL)
        
        # Safe News Check
        if news_info is None:
            in_b, ev, mins, secs = is_in_news_blackout()
            news_info = {"in_blackout": in_b, "event": ev, "mins_until": mins, "secs_remaining": secs}
            
        trend_bias, trend_score = get_trend_bias(SYMBOL)
        _, atr, _ = check_volatility_and_chop_v2(SYMBOL)
        
        # Safe extraction of session data
        def safe_float(val, default=0.0):
            try:
                return float(val) if val is not None else default
            except:
                return default

        state = {
            "timestamp": datetime.now().strftime("%H:%M:%S"),
            "bot_status": status,
            "confidence_score": safe_float(confidence),
            "current_price": safe_float(tick.ask) if tick else 0.0,
            "vwap": safe_float(session_data.get("vwap")),
            "smt_type": str(smt),
            "trend_bias": str(trend_bias),
            "trend_score": safe_float(trend_score),
            "atr": safe_float(atr),
            "spread": safe_float(tick.ask - tick.bid) if tick else 0.0,
            "news": news_info,
            "active_trade": active_trade,
            "vsa": vsa if vsa else get_vsa_analysis(SYMBOL, mt5.TIMEFRAME_M5),
            "history": get_recent_trade_history()
        }
        
        # Internal Heatbeat Log (Standardized)
        print(f"\033[94m[HB] Broadcast: {status} | Conf: {confidence}% | History: {len(state['history'])}\033[0m")
        
        requests.post(DASHBOARD_URL, json=state, timeout=1.0)
    except Exception as e:
        print(f"[HB_ERR] Dashboard update failed: {e}")
        pass

# --- RISK & VOLUME ENGINE (V1.4 NEW) ---
def calculate_bot_volume(symbol, sl_pips, risk_pct=RISK_PERCENT):
    """
    Calculates lot size based on account balance and risk percentage.
    """
    try:
        account = mt5.account_info()
        if account is None: return 0.01
        
        balance = account.balance
        risk_amount = balance * (risk_pct / 100.0)
        
        symbol_info = mt5.symbol_info(symbol)
        if symbol_info is None: return 0.01
        
        tick_value = symbol_info.trade_tick_value
        point = symbol_info.point
        
        # Loss per lot in account currency
        loss_per_lot = (sl_pips / point) * tick_value
        if loss_per_lot <= 0: return 0.01
        
        lot_size = max(0.01, min(10.0, round(risk_amount / loss_per_lot, 2)))
        return lot_size
    except Exception as e:
        print(f"[X] Volume calc error: {e}")
        return 0.01

# --- MANUAL EXECUTION ENGINE (V1.4 NEW) ---
def close_all_bot_positions():
    """
    Closes all active positions opened by this bot instance.
    """
    try:
        positions = mt5.positions_get(symbol=SYMBOL)
        if not positions:
            return True
            
        closed_count = 0
        for p in positions:
            if p.magic == MAGIC_NUMBER:
                tick = mt5.symbol_info_tick(SYMBOL)
                request = {
                    "action": mt5.TRADE_ACTION_DEAL,
                    "position": p.ticket,
                    "symbol": SYMBOL,
                    "volume": p.volume,
                    "type": mt5.ORDER_TYPE_SELL if p.type == mt5.POSITION_TYPE_BUY else mt5.ORDER_TYPE_BUY,
                    "price": tick.bid if p.type == mt5.POSITION_TYPE_BUY else tick.ask,
                    "deviation": 20,
                    "magic": MAGIC_NUMBER,
                    "comment": "MANUAL_CLOSE_DASHBOARD",
                    "type_time": mt5.ORDER_TIME_GTC,
                    "type_filling": mt5.ORDER_FILLING_FOK,
                }
                result = mt5.order_send(request)
                if result.retcode == mt5.TRADE_RETCODE_DONE:
                    closed_count += 1
        
        print(f"\n\033[91m[REMOTE] Force Closed {closed_count} positions\033[0m")
        return True
    except Exception as e:
        print(f"[X] Manual close fail: {e}")
        return False

def execute_manual_buy():
    """
    Executes a manual buy order with Two-Step Execution (Entry then SL/TP).
    This is the most robust way to solve 10027 (Invalid Fill) errors.
    """
    try:
        # 1. Prepare Protection Levels
        _, atr, _ = check_volatility_and_chop_v2(SYMBOL)
        sl_points = max(atr * 1.5, 40.0) 
        lot_size = calculate_bot_volume(SYMBOL, sl_points)
        
        tick = mt5.symbol_info_tick(SYMBOL)
        
        # 2. STEP 1: OPEN POSITION (No SL/TP initially to bypass broker restrictions)
        base_request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": SYMBOL,
            "volume": lot_size,
            "type": mt5.ORDER_TYPE_BUY,
            "price": tick.ask,
            "deviation": 50,
            "magic": MAGIC_NUMBER,
            "comment": "MANUAL_BUY_DASHBOARD",
            "type_time": mt5.ORDER_TIME_GTC,
        }
        
        # Probe for the correct simple filling mode
        filling_modes = [mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_IOC, getattr(mt5, 'ORDER_FILLING_RETURN', 2)]
        result = None
        
        for mode in filling_modes:
            request = base_request.copy()
            request["type_filling"] = mode
            request["price"] = mt5.symbol_info_tick(SYMBOL).ask # Refresh price
            
            result = mt5.order_send(request)
            if result is not None and result.retcode == mt5.TRADE_RETCODE_DONE:
                break
        
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            print(f"[X] PHASE 1 FAIL (Entry): {getattr(result, 'retcode', 'N/A')}")
            return False

        # 3. STEP 2: APPLY PROTECTION (Modify the newly opened position)
        ticket = result.order
        entry_price = result.price
        sl_price = entry_price - sl_points
        tp_price = entry_price + (sl_points * 2)
        
        modify_request = {
            "action": mt5.TRADE_ACTION_SLTP,
            "position": ticket,
            "symbol": SYMBOL,
            "sl": sl_price,
            "tp": tp_price,
            "magic": MAGIC_NUMBER
        }
        
        time.sleep(0.5) # Brief pause for MT5 to register the ticket
        mod_result = mt5.order_send(modify_request)
        if mod_result.retcode == mt5.TRADE_RETCODE_DONE:
            print(f"\n\033[92m[REMOTE] Manual BUY Complete (Entry + Protection Applied)\033[0m")
            print(f"   -> Ticket: {ticket} | Lots: {lot_size} | SL: {sl_price:.2f}")
        else:
            print(f"\n\033[93m[WARNING] Entry OK, but SL/TP failed (Code: {mod_result.retcode}). Please check MT5.\033[0m")
            
        return True
    except Exception as e:
        print(f"[X] Manual buy fail: {e}")
        return False

def get_recent_trade_history(limit=15):
    """
    Fetches completed trade history from MT5.
    """
    try:
        from_date = datetime.now() - timedelta(days=7)
        to_date = datetime.now() + timedelta(days=1)
        
        deals = mt5.history_deals_get(from_date, to_date, group=f"*{SYMBOL}*")
        if deals is None or len(deals) == 0:
            return []
            
        history = []
        # Filter for our magic number and closed trades
        for d in reversed(deals):
            if d.magic == MAGIC_NUMBER and d.entry == 1: # Entry type 1 is 'Out' (Closing a trade)
                history.append({
                    "time": datetime.fromtimestamp(d.time).strftime("%H:%M"),
                    "ticket": d.ticket,
                    "profit": d.profit,
                    "volume": d.volume
                })
                if len(history) >= limit:
                    break
        return history
    except:
        return []

# --- REMOTE COMMAND LISTENER (V1.4 NEW) ---
def start_command_listener():
    """
    Background thread to listen for commands and execute them instantly.
    """
    def on_message(ws, message):
        global GLOBAL_TRADING_ENABLED
        try:
            data = json.loads(message)
            cmd = data.get("command", "").upper()
            
            if cmd == "STOP":
                GLOBAL_TRADING_ENABLED = False
                print("\n\033[91m[REMOTE] PAUSE Command Received\033[0m")
            elif cmd == "START":
                GLOBAL_TRADING_ENABLED = True
                print("\n\033[92m[REMOTE] START Command Received\033[0m")
            elif cmd == "BUY":
                print("\n\033[94m[REMOTE] Executing Instant BUY...\033[0m")
                execute_manual_buy()
            elif cmd == "CLOSE_ALL":
                print("\n\033[94m[REMOTE] Executing Instant CLOSE ALL...\033[0m")
                close_all_bot_positions()
        except Exception as e:
            print(f"[CMD] Error parsing command: {e}")

    def on_error(ws, error):
        print(f"\033[91m[CMD] Connection Error: {error}\033[0m")

    def on_close(ws, close_status_code, close_msg):
        print("\033[93m[CMD] Connection Lost. Retrying in 5s...\033[0m")
        time.sleep(5)
        run_ws()

    def on_open(ws):
        print("\033[92m[CMD] Remote Link to Bridge ESTABLISHED\033[0m")

    def run_ws():
        try:
            ws = websocket.WebSocketApp(BOT_CMD_URL,
                                      on_open=on_open,
                                      on_message=on_message,
                                      on_error=on_error,
                                      on_close=on_close)
            ws.run_forever()
        except Exception as e:
            print(f"[CMD] Thread Error: {e}")
            time.sleep(5)
            run_ws()

    threading.Thread(target=run_ws, daemon=True).start()

# --- 1. ENHANCED DATA FUNCTIONS ---
def get_data(symbol, timeframe, num_candles):
    rates = mt5.copy_rates_from_pos(symbol, timeframe, 0, num_candles)
    if rates is None or len(rates) == 0: 
        return None
    df = pd.DataFrame(rates)
    df['time'] = pd.to_datetime(df['time'], unit='s')
    return df

def get_vsa_analysis(symbol, timeframe, lookback=20):
    """Analyzes Volume and Spread to find Institutional activity."""
    df = get_data(symbol, timeframe, lookback + 5)
    if df is None or len(df) < lookback:
        return {"signal": "NEUTRAL", "rv": 1.0, "spread_type": "NORMAL"}

    # Calculate Volume SMA and Relative Volume (RV)
    df['vol_sma'] = df['tick_volume'].rolling(window=lookback).mean()
    current_vol = df['tick_volume'].iloc[-1]
    avg_vol = df['vol_sma'].iloc[-1]
    rv = current_vol / avg_vol if avg_vol > 0 else 1.0

    # Calculate Spread (High - Low)
    df['spread'] = df['high'] - df['low']
    avg_spread = df['spread'].rolling(window=lookback).mean().iloc[-1]
    current_spread = df['high'].iloc[-1] - df['low'].iloc[-1]

    # VSA Logic Gates
    vsa_signal = "NEUTRAL"
    spread_type = "WIDE" if current_spread > avg_spread else "NARROW"

    if rv > 2.0 and spread_type == "NARROW":
        vsa_signal = "ABSORPTION"  # High effort, low result (potential reversal)
    elif rv > 1.5 and spread_type == "WIDE":
        vsa_signal = "CONFIRMED_MOMENTUM" # High effort, high result
    elif rv < 0.7:
        vsa_signal = "NO_DEMAND_SUPPLY" # Low professional interest

    return {"signal": vsa_signal, "rv": round(rv, 2), "spread_type": spread_type}    

def get_trend_bias(symbol):
    """Returns trend strength for buy-only bias selection"""
    df = get_data(symbol, mt5.TIMEFRAME_H1, 50)
    if df is None or len(df) < 50: 
        return "UNKNOWN", 0.0
    
    df['ema_20'] = df['close'].ewm(span=20, adjust=False).mean()
    df['ema_50'] = df['close'].ewm(span=50, adjust=False).mean()
    
    price = df['close'].iloc[-1]
    ema20 = df['ema_20'].iloc[-1]
    ema50 = df['ema_50'].iloc[-1]
    
    score = 0
    if price > ema20: score += 30
    if price > ema50: score += 30
    if ema20 > ema50: score += 40
    
    if score >= 80:
        return "STRONG_BULL", score
    elif score >= 50:
        return "WEAK_BULL", score
    elif score >= 30:
        return "RECOVERY", score
    else:
        return "BEAR", score

def check_volatility_and_chop_v2(symbol):
    """Wider ATR bounds for more opportunities"""
    df = get_data(symbol, mt5.TIMEFRAME_M15, 20)
    if df is None: 
        return False, 0.0
    
    df['prev_close'] = df['close'].shift(1)
    df['tr0'] = abs(df['high'] - df['low'])
    df['tr1'] = abs(df['high'] - df['prev_close'])
    df['tr2'] = abs(df['low'] - df['prev_close'])
    df['tr'] = df[['tr0', 'tr1', 'tr2']].max(axis=1)
    atr = df['tr'].rolling(window=14).mean().iloc[-1]
    
    atr_trend = "EXPANDING" if atr > df['tr'].iloc[-5:].mean() else "CONTRACTING"
    is_safe = (MIN_ATR <= atr <= MAX_ATR)
    return is_safe, atr, atr_trend

def is_spread_acceptable(symbol, atr):
    """Dynamic spread check - spread must be < 15% of ATR"""
    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        return False, 999.0
    
    spread = abs(tick.ask - tick.bid)
    spread_pct_of_atr = (spread / atr) * 100 if atr > 0 else 999
    
    acceptable = spread <= MAX_SPREAD and spread_pct_of_atr <= 15.0
    return acceptable, spread

def check_sp500_confluence_optional():
    """Optional boost, not requirement"""
    try:
        df = get_data(CORR_SYMBOL, mt5.TIMEFRAME_M15, 30)
        if df is None: 
            return True 
        df['ema_20'] = df['close'].ewm(span=20, adjust=False).mean()
        return df['close'].iloc[-1] > df['ema_20'].iloc[-1]
    except:
        return True

def calculate_rsi(series, period=14):
    delta = series.diff()
    gain = (delta.where(delta > 0, 0)).rolling(window=period).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(window=period).mean()
    rs = gain / loss.replace(0, 0.001)
    return 100 - (100 / (1 + rs))

def is_in_trading_window(hour):
    for window_name, (start, end) in TRADING_WINDOWS.items():
        if start <= hour < end:
            return True, window_name
    return False, None

def is_premarket(hour):
    return PRE_MARKET_START_HOUR <= hour < PRE_MARKET_END_HOUR

# --- 1B. VWAP & SESSION TRACKING FUNCTIONS ---
def calculate_vwap(symbol, lookback=100):
    """
    Calculate Daily VWAP that resets at 14:00 UTC (NY Open).
    Formula: VWAP = cumsum(price * volume) / cumsum(volume)
    Uses typical price = (High + Low + Close) / 3
    """
    df = get_data(symbol, mt5.TIMEFRAME_M15, lookback)
    if df is None or len(df) < 5:
        return None
    
    current_hour = datetime.now(timezone.utc).hour
    current_date = datetime.now(timezone.utc).date()
    
    df['typical_price'] = (df['high'] + df['low'] + df['close']) / 3
    df['pv'] = df['typical_price'] * df['tick_volume']
    
    if current_hour >= NY_VWAP_RESET_HOUR:
        df_session = df[df['time'].dt.date == current_date]
        df_session = df_session[df_session['time'].dt.hour >= NY_VWAP_RESET_HOUR]
    else:
        yesterday = current_date - timedelta(days=1)
        df_session = df[df['time'].dt.date == yesterday]
        df_session = df_session[df_session['time'].dt.hour >= NY_VWAP_RESET_HOUR]
    
    if df_session.empty or df_session['tick_volume'].sum() == 0:
        return None
    
    cum_pv = df_session['pv'].sum()
    cum_vol = df_session['tick_volume'].sum()
    
    vwap = cum_pv / cum_vol if cum_vol > 0 else None
    return vwap


def get_prior_day_data(symbol):
    """
    Fetches the previous trading day's OHLC data.
    Returns: {'close': price, 'high': price, 'low': price} or None
    """
    df = get_data(symbol, mt5.TIMEFRAME_D1, 10)
    if df is None or len(df) < 2:
        return None
    
    prior_day = df.iloc[-2]
    
    return {
        'close': float(prior_day['close']),
        'high': float(prior_day['high']),
        'low': float(prior_day['low']),
        'open': float(prior_day['open'])
    }


def analyze_gap(symbol):
    """
    Analyzes gap at NY open (14:00 UTC).
    gap_size = prior_close - current_open (positive = gap down)
    """
    global session_data
    
    if session_data.get("gap_analyzed"):
        return
    
    current_date = datetime.now(timezone.utc).date()
    prior_data = get_prior_day_data(symbol)
    
    if prior_data is None:
        return
    
    df_today = get_data(symbol, mt5.TIMEFRAME_M15, 10)
    if df_today is None:
        return
    
    today_df = df_today[df_today['time'].dt.date == current_date]
    if today_df.empty:
        return
    
    first_candle = today_df.iloc[0]
    current_open = float(first_candle['open'])
    
    prior_close = prior_data['close']
    prior_high = prior_data['high']
    prior_low = prior_data['low']
    
    gap_size = prior_close - current_open
    
    session_data["prior_close"] = prior_close
    session_data["prior_high"] = prior_high
    session_data["prior_low"] = prior_low
    session_data["gap_size"] = gap_size
    
    if gap_size > 0:
        session_data["gap_direction"] = "DOWN"
        vol_safe, atr, _ = check_volatility_and_chop_v2(symbol)
        gap_pct_of_atr = (gap_size / atr) if atr > 0 else 999
        
        inside_range = prior_low <= current_open <= prior_high
        
        print(f"\n[STAT] GAP ANALYSIS (14:00 UTC)")
        print(f"   Prior Day: H={prior_high:.2f} L={prior_low:.2f} C={prior_close:.2f}")
        print(f"   Today Open: {current_open:.2f}")
        print(f"   Gap Size: {gap_size:.2f} pts ({gap_pct_of_atr:.2%} of ATR)")
        print(f"   Inside Range: {inside_range}")
        print(f"   Gap Type: {'SMALL (Tradeable)' if gap_pct_of_atr < 0.3 else 'MEDIUM' if gap_pct_of_atr < 0.7 else 'LARGE (Skip)'}")
    elif gap_size < 0:
        session_data["gap_direction"] = "UP"
        print(f"\n[STAT] GAP ANALYSIS: Gap UP detected ({abs(gap_size):.2f} pts) - No action for Buy bot")
    else:
        session_data["gap_direction"] = None
    
    session_data["gap_analyzed"] = True


def update_session_data(symbol):
    """
    Updates global session_data with current Asia Range, ORB, and Prior Day data.
    Resets at start of new trading day.
    """
    global session_data
    
    current_date = datetime.now(timezone.utc).date()
    current_hour = datetime.now(timezone.utc).hour
    current_minute = datetime.now(timezone.utc).minute
    
    if session_data["date"] != current_date:
        session_data = {
            "date": current_date,
            "asia_high": None,
            "asia_low": None,
            "orb_high": None,
            "orb_low": None,
            "orb_established": False,
            "vwap": None,
            "prior_close": None,
            "prior_high": None,
            "prior_low": None,
            "gap_analyzed": False,
            "gap_size": None,
            "gap_direction": None,
            "minutes_below_vwap": 0,
            "reclaim_fired_today": False,
            "last_vwap_check": None,
            "was_below_vwap": False,
            "amd_fired_today": False,
            "amd_sweep_low": None,
            "amd_sweep_high": None,
            "amd_sweep_detected": False,
            "amd_in_sweep_phase": False
        }
    
    df = get_data(symbol, mt5.TIMEFRAME_M15, 100)
    if df is None:
        return
    
    today_df = df[df['time'].dt.date == current_date]
    
    asia_today = today_df[(today_df['time'].dt.hour >= ASIA_START_HOUR) & 
                           (today_df['time'].dt.hour < ASIA_END_HOUR)]
    if not asia_today.empty:
        session_data["asia_high"] = asia_today['high'].max()
        session_data["asia_low"] = asia_today['low'].min()
     
    combined_orb = today_df[(today_df['time'].dt.hour == ORB_START_HOUR) & 
                            (today_df['time'].dt.minute >= ORB_START_MINUTE)]
    
    if not combined_orb.empty:
        session_data["orb_high"] = combined_orb['high'].max()
        session_data["orb_low"] = combined_orb['low'].min()
        if current_hour > ORB_END_HOUR or (current_hour == ORB_END_HOUR and current_minute > ORB_END_MINUTE):
            session_data["orb_established"] = True
    
    session_data["vwap"] = calculate_vwap(symbol)
    
    tick = mt5.symbol_info_tick(symbol)
    if tick and session_data["vwap"]:
        current_price = tick.ask
        is_below = current_price < session_data["vwap"]
        
        current_time = datetime.now(timezone.utc)
        
        if session_data["last_vwap_check"] is not None:
            time_diff = (current_time - session_data["last_vwap_check"]).total_seconds() / 60.0
            
            if session_data["was_below_vwap"] and is_below:
                session_data["minutes_below_vwap"] += time_diff
        
        session_data["last_vwap_check"] = current_time
        session_data["was_below_vwap"] = is_below
    
    if current_hour >= 14 and not session_data.get("gap_analyzed"):
        analyze_gap(symbol)


def get_orb_volume_filter(symbol, lookback=20):
    """
    Check if current volume exceeds 130% of the previous 20-bar average.
    Returns (passes_filter, current_vol, avg_vol)
    """
    df = get_data(symbol, mt5.TIMEFRAME_M15, lookback + 5)
    if df is None or len(df) < lookback + 2:
        return True, 0, 0
    
    current_vol = df['tick_volume'].iloc[-1]
    avg_vol = df['tick_volume'].iloc[-lookback:-1].mean()
    
    threshold = avg_vol * 1.30
    passes = current_vol >= threshold
    
    return passes, current_vol, avg_vol


def check_price_above_vwap():
    """
    Global filter: Returns True if current price is above VWAP.
    Used to filter all buy entries.
    """
    if session_data["vwap"] is None:
        return True
    
    tick = mt5.symbol_info_tick(SYMBOL)
    if tick is None:
        return True
    
    return tick.ask > session_data["vwap"]

# --- 2. TRADE INVALIDATION HELPER FUNCTIONS ---
def check_m5_vwap_below(symbol):
    """
    Check if last 2 M5 candles closed below VWAP.
    Returns True if both candles closed below VWAP.
    """
    vwap = session_data.get("vwap")
    if vwap is None:
        return False
    
    df = get_data(symbol, mt5.TIMEFRAME_M5, 5)
    if df is None or len(df) < 3:
        return False
    
    prev_close = df['close'].iloc[-2]
    curr_close = df['close'].iloc[-1]
    
    return prev_close < vwap and curr_close < vwap


def get_m5_swing_low(symbol, lookback=10):
    """
    Get the most recent M5 swing low.
    Returns price level of the swing low.
    """
    df = get_data(symbol, mt5.TIMEFRAME_M5, lookback + 5)
    if df is None or len(df) < lookback:
        return None
    
    for i in range(len(df) - 2, 2, -1):
        if df['low'].iloc[i] < df['low'].iloc[i-1] and df['low'].iloc[i] < df['low'].iloc[i+1]:
            return float(df['low'].iloc[i])
    
    return None


def get_m5_bos_level(symbol, lookback=20):
    """
    Get the most recent M5 Break of Structure level.
    Returns the high of the candle before the swing low.
    """
    df = get_data(symbol, mt5.TIMEFRAME_M5, lookback + 5)
    if df is None or len(df) < lookback:
        return None
    
    for i in range(len(df) - 2, 3, -1):
        if df['low'].iloc[i] < df['low'].iloc[i-1] and df['low'].iloc[i] < df['low'].iloc[i+1]:
            return float(df['high'].iloc[i-1])
    
    return None


def check_tier1_invalidation(symbol, strategy_reason, orb_high, bos_level, entry_price, current_price, tp_price, elapsed):
    """
    Tier 1: Hard Invalidation checks.
    Returns (should_exit, exit_reason) tuple.
    """
    if elapsed < 180:
        return False, None
    
    reward_distance = tp_price - entry_price
    half_tp_distance = reward_distance * 0.50
    
    if current_price < entry_price:
        pass
    
    if "ORB" in strategy_reason and orb_high is not None:
        df_m5 = get_data(symbol, mt5.TIMEFRAME_M5, 3)
        if df_m5 is not None and len(df_m5) >= 2:
            prev_close = df_m5['close'].iloc[-2]
            if prev_close < orb_high:
                return True, "EXIT_ORB_FAILURE"
    
    if ("Silver_Bullet" in strategy_reason or "AMD" in strategy_reason) and bos_level is not None:
        df_m5 = get_data(symbol, mt5.TIMEFRAME_M5, 3)
        if df_m5 is not None and len(df_m5) >= 2:
            prev_close = df_m5['close'].iloc[-2]
            if prev_close < bos_level:
                return True, "EXIT_SB_AMD_FAILURE"
    
    if current_price < entry_price:
        trend_bias, trend_score = get_trend_bias(symbol)
        if trend_score < 30:
            distance_traveled = entry_price - current_price
            if distance_traveled < half_tp_distance:
                return True, "EXIT_TREND_FLIP"
        
        if check_m5_vwap_below(symbol):
            return True, "EXIT_VWAP_BREAKDOWN"
    
    return False, None


def check_tier2_invalidation(symbol, current_price, entry_price, tp_price, current_sl):
    """
    Tier 2: Soft Invalidation checks.
    Returns (tighten_sl, new_sl, tighten_reason) tuple.
    """
    reward_distance = tp_price - entry_price
    progress_threshold = reward_distance * 0.20
    
    distance_in_favor = current_price - entry_price
    
    if distance_in_favor > progress_threshold:
        vsa = get_vsa_analysis(symbol, mt5.TIMEFRAME_M1)
        if vsa['signal'] == "NO_DEMAND_SUPPLY" and vsa['rv'] < 0.6:
            swing_low = get_m5_swing_low(symbol)
            if swing_low is not None and swing_low > current_sl:
                return True, swing_low, "SOFT_VSA_COLLAPSE"
        
        smt_type, _ = check_smt_divergence()
        if smt_type != "BULLISH_SMT":
            be_sl = entry_price + 0.15
            if be_sl > current_sl:
                return True, be_sl, "SOFT_SMT_REVERSAL"
    
    return False, None, None


# --- 2. ENHANCED TRIGGER SYSTEM ---
def check_ltf_trigger_v2(symbol, zone_low, zone_high, aggressive=True):
    """
    Enhanced triggers optimized for both trend continuation and sharp bear-market reversals.
    Returns: (triggered, pattern_name, confidence_score)
    """
    df = get_data(symbol, mt5.TIMEFRAME_M1, 10)
    if df is None or len(df) < 5:
        return False, "NO_DATA", 0
    
    latest = df.iloc[-1]
    prev = df.iloc[-2]
    
    # Relaxed zone check - check if the LOW touched the zone, even if the candle closed higher.
    buffer = (zone_high - zone_low) * 0.05 if zone_high > zone_low else 3.0
    touched_zone = (zone_low - buffer) <= latest['low'] <= (zone_high + buffer) or \
                   (zone_low - buffer) <= prev['low'] <= (zone_high + buffer)
                    
    if not touched_zone and not aggressive:
        return False, "OUT_OF_ZONE", 0
        
    patterns = []
    
    body = abs(latest['close'] - latest['open'])
    lower_wick = min(latest['open'], latest['close']) - latest['low']
    upper_wick = latest['high'] - max(latest['open'], latest['close'])
    
    # 1. EXHAUSTION PIN BAR (The Bear Market Killer)
    if lower_wick > (body * 2.5) and lower_wick > upper_wick and latest['close'] > latest['open']:
        patterns.append(("EXHAUSTION_PIN", 95))
        
    # 2. VIOLENT ENGULFING (Institutional buying)
    if (prev['close'] < prev['open'] and 
        latest['close'] > latest['open'] and 
        latest['close'] > prev['high'] and 
        latest['open'] <= prev['close']):
        patterns.append(("VIOLENT_ENGULFING", 90))
        
    # 3. THE "SWEEP & RECOVER" (Classic liquidity trap)
    if prev['low'] < (zone_low - buffer) and latest['close'] > zone_low and latest['close'] > latest['open']:
        patterns.append(("SWEEP_RECOVERY", 85))

    # 4. Standard Hammer (Retained for regular pullback entries)
    if lower_wick > body * 1.5 and latest['close'] >= prev['close']:
        patterns.append(("HAMMER", 75))
        
    # 5. Momentum continuation
    if latest['close'] > latest['open'] and prev['close'] > prev['open'] and latest['close'] > prev['close']:
        patterns.append(("MOMENTUM_2CANDLE", 65))
        
    if patterns:
        best_pattern = max(patterns, key=lambda x: x[1])
        return True, best_pattern[0], best_pattern[1]
        
    return False, "NO_PATTERN", 0

def check_ltf_trigger_v3_vsa(symbol, zone_low, zone_high, aggressive=True):
    # Call the original logic first
    triggered, pattern, base_conf = check_ltf_trigger_v2(symbol, zone_low, zone_high, aggressive)
    
    if not triggered:
        return False, "NO_PATTERN", 0

    # Get VSA context for the M1 (Entry) timeframe
    vsa = get_vsa_analysis(symbol, mt5.TIMEFRAME_M1)
    
    vsa_bonus = 0
    if vsa['signal'] == "ABSORPTION" or vsa['rv'] > 1.8:
        vsa_bonus = 15  # Institutional "Stopping Volume"
    elif vsa['signal'] == "NO_DEMAND_SUPPLY":
        vsa_bonus = -20 # Retail-only move, likely a trap
        if base_conf > 0:
            print(f"   [DEF] Setup Ignored: {pattern} detected, but VSA shows NO_DEMAND (RV: {vsa['rv']}).")

    final_conf = min(100, max(0, base_conf + vsa_bonus))
    
    # Optional: Filter out low-volume patterns entirely
    if vsa['rv'] < 0.6 and not aggressive:
        return False, f"{pattern}_LOW_VOL", 0

    return True, f"{pattern}_VSA_{vsa['signal']}", final_conf

def check_ltf_trigger_v4_advanced(symbol, zone_low, zone_high, aggressive=True):
    # Base pattern + VSA logic
    triggered, pattern, final_conf = check_ltf_trigger_v3_vsa(symbol, zone_low, zone_high, aggressive)
    
    if not triggered:
        return False, "NO_PATTERN", 0

    # ADDED: SMT Check
    smt_type, smt_mult = check_smt_divergence()
    
    if smt_type == "BULLISH_SMT":
        final_conf = min(100, final_conf * smt_mult + 10) # Heavy boost
        pattern += "_SMT_CONFIRMED"
        print(f"💎 SMT DIVERGENCE DETECTED! (US500 Holding Higher Low)")

    return True, pattern, final_conf

# --- 3. STRATEGY SCANNERS (BUY-ONLY) ---
def get_premarket_range_v2(symbol):
    today = datetime.now().date()
    df = get_data(symbol, mt5.TIMEFRAME_M15, 100)
    if df is not None:
        pm_df = df[(df['time'].dt.date == today) & 
                   (df['time'].dt.hour >= PRE_MARKET_START_HOUR) & 
                   (df['time'].dt.hour < PRE_MARKET_END_HOUR)]
        if not pm_df.empty:
            return pm_df['high'].max(), pm_df['low'].min(), "TODAY"
    
    yest_df = df[df['time'].dt.date == today - timedelta(days=1)] if df is not None else None
    if yest_df is not None and not yest_df.empty:
        return yest_df['high'].max(), yest_df['low'].min(), "YESTERDAY"
    return None, None, "NONE"

def get_volume_profile_poc(df, lookback=50):
    """
    Calculate Volume Profile Point of Control (POC) and Value Area.
    Returns: {'poc': price, 'vah': price, 'val': price, 'profile': dict}
    """
    if df is None or len(df) < lookback:
        return {'poc': None, 'vah': None, 'val': None, 'profile': {}}
    
    df = df.iloc[-lookback:].copy()
    df['typical'] = (df['high'] + df['low'] + df['close']) / 3
    
    price_bins = pd.cut(df['typical'], bins=20)
    volume_by_price = df.groupby(price_bins, observed=True)['tick_volume'].sum()
    
    if volume_by_price.empty:
        return {'poc': None, 'vah': None, 'val': None, 'profile': {}}
    
    total_volume = volume_by_price.sum()
    poc_price = volume_by_price.idxmax().mid
    
    cumsum_vol = 0
    vah_price = poc_price
    val_price = poc_price
    
    for bin_range, vol in volume_by_price.sort_index().items():
        cumsum_vol += vol
        if cumsum_vol <= total_volume * 0.70:
            vah_price = bin_range.mid
        if cumsum_vol >= total_volume * 0.30:
            val_price = bin_range.mid
            break
    
    return {
        'poc': float(poc_price) if poc_price else None,
        'vah': float(vah_price) if vah_price else None,
        'val': float(val_price) if val_price else None,
        'profile': volume_by_price.to_dict()
    }


def find_fvg_and_ob(symbol, timeframe=mt5.TIMEFRAME_M15, lookback=50):
    """
    Refactored FVG and Order Block finder with Volume Profile POC.
    Returns: (fvg_bot, fvg_top, ob_high, ob_low, vp_data)
    """
    df = get_data(symbol, timeframe, lookback)
    if df is None or len(df) < 10:
        return None, None, None, None, None
    
    vp_data = get_volume_profile_poc(df, lookback)
    
    for i in range(len(df)-1, 3, -1):
        if df['low'].iloc[i] > df['high'].iloc[i-2]:
            fvg_top = df['high'].iloc[i-2]
            fvg_bot = df['low'].iloc[i]
            
            for j in range(i-2, max(0, i-8), -1):
                if df['close'].iloc[j] < df['open'].iloc[j]: 
                    ob_high = df['high'].iloc[j]
                    ob_low = df['low'].iloc[j]
                    return fvg_bot, fvg_top, ob_high, ob_low, vp_data
    return None, None, None, None, vp_data


def calculate_dynamic_tp(entry_price, sl_price, atr, vp_data, multiplier=2.5):
    """
    Dynamic TP Calculator: Uses ATR * multiplier or Volume Profile level, whichever is closer.
    Returns: calculated_tp_price
    """
    atr_tp = entry_price + (atr * multiplier)
    
    if vp_data is None:
        return atr_tp
    
    poc = vp_data.get('poc')
    vah = vp_data.get('vah')
    
    if vah and vah > entry_price:
        diff_poc = abs(atr_tp - poc) if poc else float('inf')
        diff_vah = abs(atr_tp - vah)
        
        if diff_vah < diff_poc * 2:
            return vah
    
    return atr_tp

def find_ema20_zone(symbol):
    df = get_data(symbol, mt5.TIMEFRAME_M5, 30)
    if df is None: return None, None
    df['ema20'] = df['close'].ewm(span=20, adjust=False).mean()
    ema20_current = df['ema20'].iloc[-1]
    return ema20_current * 0.998, ema20_current * 1.001

def find_breakout_level(symbol):
    df = get_data(symbol, mt5.TIMEFRAME_H1, 5)
    if df is None or len(df) < 3: return None
    return max(df['high'].iloc[-2], df['high'].iloc[-3])

def check_bullish_divergence_v2(symbol):
    df = get_data(symbol, mt5.TIMEFRAME_M15, 80)
    if df is None or len(df) < 60: return False, 0.0, 0.0
    
    df['rsi'] = calculate_rsi(df['close'], 14)
    recent_window = df.iloc[-25:-5]
    older_window = df.iloc[-55:-25]
    
    if len(recent_window) < 5 or len(older_window) < 5:
        return False, 0.0, 0.0
        
    recent_low_idx = recent_window['low'].idxmin()
    recent_low = df.loc[recent_low_idx, 'low']
    recent_rsi = df.loc[recent_low_idx, 'rsi']
    
    older_low_idx = older_window['low'].idxmin()
    older_low = df.loc[older_low_idx, 'low']
    older_rsi = df.loc[older_low_idx, 'rsi']
    
    is_divergence = (recent_low < older_low * 0.995) and (recent_rsi > older_rsi * 1.02) and (older_rsi < 40)
    if is_divergence:
        return True, recent_low, recent_rsi
    return False, 0.0, 0.0

def check_smt_divergence(timeframe=mt5.TIMEFRAME_M5, lookback=30):
    """Detects if USTEC and US500 have decoupled at recent swing lows."""
    # 1. Get data for both correlated symbols
    df_main = get_data(SYMBOL, timeframe, lookback)
    df_corr = get_data(CORR_SYMBOL, timeframe, lookback)
    
    if df_main is None or df_corr is None:
        return "NEUTRAL", 0.0

    # 2. Identify the most recent significant swing lows (last 2 swing points)
    # Using a simple 3-candle fractal logic (L-1 > L < L+1)
    def find_recent_lows(df):
        lows = []
        for i in range(1, len(df)-1):
            if df['low'].iloc[i] < df['low'].iloc[i-1] and df['low'].iloc[i] < df['low'].iloc[i+1]:
                lows.append(df['low'].iloc[i])
        return lows[-2:] if len(lows) >= 2 else None

    lows_main = find_recent_lows(df_main)
    lows_corr = find_recent_lows(df_corr)

    if not lows_main or not lows_corr:
        return "NEUTRAL", 0.0

    # 3. Compare the 'slope' of the lows
    # Bullish SMT: Main (USTEC) makes Lower Low, but Corr (US500) makes Higher Low
    if lows_main[1] < lows_main[0] and lows_corr[1] > lows_corr[0]:
        return "BULLISH_SMT", 1.2 # Strength multiplier
    
    return "NEUTRAL", 1.0


def get_smt_details(symbol, corr_symbol, timeframe=mt5.TIMEFRAME_M5, lookback=30):
    """
    Extended SMT check that returns details including manipulation low.
    Uses M5 or M15 to filter out market noise (no M1).
    """
    df_main = get_data(symbol, timeframe, lookback)
    df_corr = get_data(corr_symbol, timeframe, lookback)
    
    if df_main is None or df_corr is None:
        return {"has_smt": False, "type": "NEUTRAL", "manipulation_low": None}
    
    def find_recent_lows(df):
        lows = []
        for i in range(1, len(df) - 1):
            if df['low'].iloc[i] < df['low'].iloc[i - 1] and df['low'].iloc[i] < df['low'].iloc[i + 1]:
                lows.append(df['low'].iloc[i])
        return lows[-2:] if len(lows) >= 2 else None
    
    lows_main = find_recent_lows(df_main)
    lows_corr = find_recent_lows(df_corr)
    
    if not lows_main or not lows_corr:
        return {"has_smt": False, "type": "NEUTRAL", "manipulation_low": None}
    
    if lows_main[1] < lows_main[0] and lows_corr[1] > lows_corr[0]:
        return {
            "has_smt": True,
            "type": "BULLISH_SMT",
            "manipulation_low": lows_main[1],  # The lower low of USTEC
            "corr_low": lows_corr[1]
        }
    
    return {"has_smt": False, "type": "NEUTRAL", "manipulation_low": None}


def get_h1_retracement_target(symbol, lookback=50):
    """
    Calculate 50% retracement level of H1 major high-to-low range.
    Used as liquidity target for SMT-confirmed trades.
    """
    df = get_data(symbol, mt5.TIMEFRAME_H1, lookback)
    if df is None or len(df) < 20:
        return None
    
    h1_high = df['high'].iloc[-20:].max()
    h1_low = df['low'].iloc[-20:].min()
    
    range_size = h1_high - h1_low
    retracement_50 = h1_low + (range_size * 0.50)
    
    return {
        "h1_high": h1_high,
        "h1_low": h1_low,
        "range": range_size,
        "retracement_50": retracement_50
    }


# --- 4. EXECUTION ENGINE ---
def execute_buy_trade(symbol, entry_price, sl_price, tp_price, balance, strategy_reason, confidence_score=50, vsa_signal="NONE", vsa_rv=0.0, manipulation_low=None, is_smt_trade=False):
    global daily_stats
    
    is_smt_confirmed = is_smt_trade or "SMT_CONFIRMED" in strategy_reason
    
    if is_smt_confirmed and manipulation_low is None:
        smt_data = get_smt_details(symbol, CORR_SYMBOL, timeframe=mt5.TIMEFRAME_M15)
        manipulation_low = smt_data.get('manipulation_low')
    
    confidence_multiplier = 0.5 + (confidence_score / 200)
    
    if is_smt_confirmed:
        confidence_multiplier = min(confidence_multiplier, 1.0)
    
    adjusted_risk = RISK_PERCENT * confidence_multiplier
    risk_amount = balance * (adjusted_risk / 100.0)
    
    final_sl = sl_price
    final_tp = tp_price
    
    if is_smt_confirmed and manipulation_low is not None:
        final_sl = manipulation_low - 6.0
        h1_retracement = get_h1_retracement_target(symbol)
        if h1_retracement:
            final_tp = h1_retracement['retracement_50']
            print(f"💎 SMT Trade: Using structure-based TP (50% H1 Retracement)")
    
    sl_distance = abs(entry_price - final_sl)
    if sl_distance == 0: return None
    
    lot_size = calculate_bot_volume(symbol, sl_distance, adjusted_risk)
    
    print(f"\n[!] BUY SIGNAL: {strategy_reason}")
    if vsa_signal != "NONE":
        print(f"   -> Volume Context: {vsa_signal} (Relative Vol: {vsa_rv}x)")
    if is_smt_confirmed:
        print(f"   -> SMT Confluence: CONFIRMED (US500 Intermarket)")
        print(f"   -> Manipulation Low: {manipulation_low:.2f}" if manipulation_low else "")
    print(f"Confidence: {confidence_score}% | Conviction Cap: {'100%' if is_smt_confirmed else 'Normal'} | Risk: {adjusted_risk:.2f}%")
    print(f"Volume: {lot_size} lots | Entry: {entry_price:.2f}")
    print(f"SL: {final_sl:.2f} ({sl_distance:.2f}pts) | TP: {final_tp:.2f}")
    
    tick = mt5.symbol_info_tick(symbol)
    if (tick.ask - tick.bid) > MAX_SPREAD:
        print(f"[X] Spread too high: {(tick.ask - tick.bid):.2f}")
        return None
        
    request = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": symbol,
        "volume": lot_size,
        "type": mt5.ORDER_TYPE_BUY,
        "price": tick.ask,
        "sl": final_sl,
        "tp": final_tp,
        "deviation": 30,
        "magic": MAGIC_NUMBER,
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": mt5.ORDER_FILLING_FOK,
    }
    
    result = None
    for attempt in range(3):
        result = mt5.order_send(request)
        if result and result.retcode == mt5.TRADE_RETCODE_DONE:
            break
        elif result and result.retcode == mt5.TRADE_RETCODE_REQUOTE:
            time.sleep(0.5)
            tick = mt5.symbol_info_tick(symbol)
            request['price'] = tick.ask
        else:
            break
            
    if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
        print(f"[X] Order Failed! Code: {getattr(result, 'retcode', 'N/A')}")
        return None
        
    ticket = result.order
    entry_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    print(f"[OK] Trade Executed (Ticket: {ticket}). Monitoring...")

    # --- ADD THIS BLOCK FOR DISCORD NOTIFICATION ---
    msg_desc = (
        f"**Symbol:** {symbol}\n"
        f"**Strategy:** {strategy_reason}\n"
        f"**Lots:** {lot_size}\n"
        f"**Entry Price:** {entry_price:.2f}\n"
        f"**SL:** {final_sl:.2f} | **TP:** {final_tp:.2f}\n"
        f"**Confidence:** {confidence_score}%"
    )
    send_discord_notification(f"[BUY] BUY Trade Executed! (Ticket: {ticket})", msg_desc, color=0x00FF00) # Green
    # -----------------------------------------------
    
    orb_high = session_data.get("orb_high") if "ORB" in strategy_reason else None
    bos_level = get_m5_bos_level(symbol) if "Silver_Bullet" in strategy_reason or "AMD" in strategy_reason else None
    
    daily_stats["trade_count"] += 1
    if result and result.retcode == mt5.TRADE_RETCODE_DONE:
        ticket = result.order
        entry_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    monitor_and_log_trade(ticket, entry_time, symbol, lot_size, entry_price, final_sl, final_tp, strategy_reason, vsa_signal, vsa_rv, confidence_score, is_smt_confirmed, manipulation_low, adjusted_risk, orb_high, bos_level)
    return ticket

def safe_mt5_call(func, *args, max_retries=3, retry_delay=2, **kwargs):
    """Wrapper for MT5 calls with connection error handling"""
    for attempt in range(max_retries):
        try:
            result = func(*args, **kwargs)
            if result is None:
                print(f"[CONN] MT5 returned None (attempt {attempt + 1}/{max_retries})")
                time.sleep(retry_delay)
                continue
            return result, None
        except Exception as e:
            print(f"[CONN] MT5 Error: {e} (attempt {attempt + 1}/{max_retries})")
            time.sleep(retry_delay)
    return None, "CONNECTION_ERROR"

def monitor_and_log_trade(ticket, entry_time, symbol, lot_size, entry_price, sl_price, tp_price, strategy_reason, vsa_signal, vsa_rv, confidence_score=50, is_smt_confirmed=False, manipulation_low=None, adjusted_risk=RISK_PERCENT, orb_high=None, bos_level=None):
    global daily_stats
    elapsed = 0
    exit_reason = None
    
    _, atr, _ = check_volatility_and_chop_v2(symbol)
    if atr is None or atr == 0:
        atr = 20.0  

    reward_distance = tp_price - entry_price
    activation_points = reward_distance * 0.70
    trail_distance = max(15.0, atr * 1.5)
    step_points = max(2.0, reward_distance * 0.15)
    
    print(f"[STAT] Dynamic Trail Set -> ATR: {atr:.1f}pts | Reward: {reward_distance:.1f}pts")
    print(f"   -> Trail activates at: +{activation_points:.1f}pts | Trail Distance: {trail_distance:.1f}pts")
    print(f"   -> Invalidation: Grace 180s | T1: 5s interval | T2: 60s interval")
    
    current_sl = sl_price
    tightened_stop = False
    tighten_reason = None
    tier2_check_counter = 0
    
    # --- VERIFY POSITION EXISTS BEFORE MONITORING ---
    pos = None
    for initial_sync in range(15):
        all_positions, conn_error = safe_mt5_call(mt5.positions_get, symbol=symbol, magic=MAGIC_NUMBER)
        if conn_error:
            print(f"[CONN] Connection error during initial sync, retrying...")
            time.sleep(2)
            elapsed += 2
            continue
        if all_positions:
            for p in all_positions:
                if p.ticket == ticket:
                    pos = p
                    print(f"[OK] Position {ticket} confirmed. Starting monitoring...")
                    break
        if pos:
            break
        time.sleep(2)
        elapsed += 2
    
    if pos is None:
        print(f"[!] Position {ticket} NOT FOUND after 30s. Verify in MT5.")
        return
    
    while True:
        # Safety: absolute max monitoring time (8 hours)
        if elapsed > 28800:
            print(f"[!] Maximum monitoring time (8h) exceeded for ticket {ticket}. Check MT5 manually.")
            send_discord_notification(
                f"[WARNING] Trade {ticket} Monitoring Timeout",
                f"Position has been monitored for over 8 hours.\nPlease check MT5 manually.",
                color=0xFF0000
            )
            break
        
        all_positions, conn_error = safe_mt5_call(mt5.positions_get, symbol=symbol, magic=MAGIC_NUMBER)
        if conn_error:
            print(f"[CONN] Connection error during monitoring, retrying...")
            time.sleep(5)
            elapsed += 5
            continue
        pos = None
        
        if all_positions:
            for p in all_positions:
                if p.ticket == ticket:
                    pos = p
                    break
        
        if pos is None:
            empty_sync_attempts = 0
            connection_failed = False
            while empty_sync_attempts < 3:
                time.sleep(2)
                elapsed += 2
                all_positions, conn_error = safe_mt5_call(mt5.positions_get, symbol=symbol, magic=MAGIC_NUMBER)
                if conn_error:
                    connection_failed = True
                    empty_sync_attempts += 1
                    print(f"[CONN] Connection error, retry {empty_sync_attempts}/3...")
                    continue
                if all_positions:
                    for p in all_positions:
                        if p.ticket == ticket:
                            pos = p
                            break
                if pos:
                    break
                empty_sync_attempts += 1
                print(f"[SYNC] MT5 check {empty_sync_attempts}/3 for ticket {ticket}...")
            
            if pos is None and connection_failed:
                print(f"[CONN] Connection lost for extended period. Waiting and retrying...")
                time.sleep(10)
                elapsed += 10
                continue
            elif pos is None and not connection_failed:
                # Position not found, but no connection error
                # Verify if trade is actually closed before exiting
                deals_check, _ = safe_mt5_call(mt5.history_deals_get, position=ticket)
                if deals_check and len(deals_check) > 1:
                    # Trade IS actually closed - proceed to closed logic
                    break
                else:
                    # Trade NOT closed - continue monitoring
                    print(f"[SYNC] Position {ticket} not found but not in history. Retrying...")
                    time.sleep(5)
                    elapsed += 5
                    continue
        
        if pos:
            current_price = pos.price_current
            
            if pos.type == mt5.ORDER_TYPE_BUY:
                distance_in_favor = current_price - entry_price
                be_trigger = reward_distance * 0.40
                
                if distance_in_favor >= be_trigger and current_sl < entry_price:
                    be_sl = entry_price + 0.15
                    if be_sl > current_sl:
                        request = {
                            "action": mt5.TRADE_ACTION_SLTP,
                            "position": ticket,
                            "symbol": symbol,
                            "sl": be_sl,
                            "tp": pos.tp,
                            "magic": MAGIC_NUMBER
                        }
                        result = mt5.order_send(request)
                        if result.retcode == mt5.TRADE_RETCODE_DONE:
                            print(f"[DEF] BREAKEVEN HIT: Price at {current_price:.2f}. SL secured at {be_sl:.2f}")
                            current_sl = be_sl
                
                elif distance_in_favor >= activation_points:
                    proposed_sl = current_price - trail_distance
                    if proposed_sl > (current_sl + step_points):
                        if not tightened_stop or proposed_sl > current_sl:
                            request = {
                                "action": mt5.TRADE_ACTION_SLTP,
                                "position": ticket,
                                "symbol": symbol,
                                "sl": proposed_sl,
                                "tp": pos.tp,
                                "magic": MAGIC_NUMBER
                            }
                            result = mt5.order_send(request)
                            if result.retcode == mt5.TRADE_RETCODE_DONE:
                                locked_profit = proposed_sl - entry_price
                                print(f"[UP] TRAIL UP: SL moved to {proposed_sl:.2f} (Locked in {locked_profit:.2f} pts)")
                                current_sl = proposed_sl
                            else:
                                print(f"[!] Trailing SL update failed. Code: {result.retcode}")
                
                # --- TIER 1: HARD INVALIDATION (Every 5 seconds, after 180s grace) ---
                should_exit, exit_rsn = check_tier1_invalidation(
                    symbol, strategy_reason, orb_high, bos_level,
                    entry_price, current_price, tp_price, elapsed
                )
                if should_exit:
                    print(f"\n[X] TIER 1 INVALIDATION: {exit_rsn}")
                    exit_reason = exit_rsn
                    close_trade(ticket, symbol, current_price)
                    return
                
                # --- TIER 2: SOFT INVALIDATION (Every 60 seconds) ---
                tier2_check_counter += 5
                if tier2_check_counter >= 60:
                    tier2_check_counter = 0
                    tighten_sl, new_sl, tighten_rsn = check_tier2_invalidation(
                        symbol, current_price, entry_price, tp_price, current_sl
                    )
                    if tighten_sl and new_sl > current_sl:
                        request = {
                            "action": mt5.TRADE_ACTION_SLTP,
                            "position": ticket,
                            "symbol": symbol,
                            "sl": new_sl,
                            "tp": pos.tp,
                            "magic": MAGIC_NUMBER
                        }
                        result = mt5.order_send(request)
                        if result.retcode == mt5.TRADE_RETCODE_DONE:
                            print(f"[DEF] TIER 2 TIGHTEN: {tighten_rsn} - SL moved to {new_sl:.2f}")
                            current_sl = new_sl
                            tightened_stop = True
                            tighten_reason = tighten_rsn
                
                if elapsed % 30 == 0 and elapsed >= 180:
                    vsa = get_vsa_analysis(symbol, mt5.TIMEFRAME_M1)
                    print(f"[MON] {elapsed}s | Price: {current_price:.2f} | SL: {current_sl:.2f} | VSA: {vsa['signal']} ({vsa['rv']})")
        
        time.sleep(5)  
        elapsed += 5
        
    # --- TRADE CLOSED LOGIC ---
    deals = None
    for sync_attempt in range(5):
        time.sleep(3)
        deals, conn_error = safe_mt5_call(mt5.history_deals_get, position=ticket)
        if conn_error:
            print(f"[CONN] Connection error during history sync, retry {sync_attempt + 1}/5...")
            continue
        if deals and len(deals) > 1:
            break
        print(f"[SYNC] Waiting for MT5 history... {sync_attempt + 1}/5")
    
    if deals is None or len(deals) <= 1:
        # Safety net: check if the position is somehow still open
        all_positions, _ = safe_mt5_call(mt5.positions_get, symbol=symbol, magic=MAGIC_NUMBER)
        pos_still_open = False
        if all_positions:
            for p in all_positions:
                if p.ticket == ticket:
                    pos_still_open = True
                    break
        
        if pos_still_open:
            print(f"\n[!] Trade {ticket} still open after monitoring exit (8h timeout reached).")
            print(f"[!] Last SL: {current_sl:.2f}. Trade will be passively monitored by master loop.")
            send_discord_notification(
                f"[WARNING] Trade {ticket} Still Open",
                f"Monitoring timeout reached but position is still active.\nLast SL: {current_sl:.2f}\nThe master loop will continue passive monitoring.",
                color=0xFF0000
            )
            return
        
        # Position closed but history not yet available
        close_price, profit, outcome = 0.0, 0.0, "UNKNOWN"
        print(f"\n[!] Trade {ticket} appears closed but history not found. Last SL: {current_sl:.2f}")
        print(f"[!] Verify ticket {ticket} in MT5 terminal.")
        return
    
    # Trade confirmed closed with history
    profit = sum(d.profit for d in deals)
    close_price = deals[-1].price
    
    if exit_reason:
        outcome = f"EXIT_{exit_reason}"
    elif profit > 0:
        outcome = "WIN"
    elif profit <= 0 and current_sl > entry_price:
        outcome = "WIN (TRAILED)"
    else:
        outcome = "LOSS"
    
    print(f"\n[CLOSE] Trade {ticket} Closed: {outcome} | P&L: ${profit:.2f}")

    embed_color = 0x00FF00 if profit > 0 else 0xFF0000
    close_desc = (
        f"**Symbol:** {symbol}\n"
        f"**Outcome:** {outcome}\n"
        f"**P&L:** ${profit:.2f}\n"
        f"**Close Price:** {close_price:.2f}\n"
        f"**Exit Reason:** {exit_reason or 'TP/SL/HIT'}"
    )
    send_discord_notification(f"[CLOSE] Trade Closed (Ticket: {ticket})", close_desc, color=embed_color)
    
    daily_stats["last_trade_profit"] = profit
    if profit < 0 and "TRAILED" not in outcome and not exit_reason: 
        daily_stats["consecutive_losses"] += 1
    else: 
        daily_stats["consecutive_losses"] = 0
    
    log_filename = "USTEC_Improved_V1.4.csv"
    file_exists = os.path.isfile(log_filename)
    sl_distance = abs(entry_price - sl_price)
    tp_distance = tp_price - entry_price if tp_price else 0
    account = mt5.account_info()
    balance = account.balance if account else 0
    with open(log_filename, mode='a', newline='') as file:
        writer = csv.writer(file)
        if not file_exists:
            writer.writerow([
                "Entry_Time", "Symbol", "Strategy", "Confidence", "SMT_Confirmed",
                "Manipulation_Low", "VSA_Signal", "VSA_RV",
                "Lot_Size", "Risk_Pct", "Balance", "Entry_Price", "SL", "TP",
                "SL_Distance", "TP_Distance", "Close_Price", "Profit", "Outcome",
                "Exit_Reason", "Tighten_Reason"
            ])
        writer.writerow([
            entry_time, symbol, strategy_reason, confidence_score, is_smt_confirmed,
            manipulation_low if manipulation_low else "", vsa_signal, vsa_rv,
            lot_size, adjusted_risk, balance, entry_price, sl_price, tp_price,
            sl_distance, tp_distance, close_price, profit, outcome,
            exit_reason or "", tighten_reason or ""
        ])


def close_trade(ticket, symbol, current_price):
    """Close trade at market price."""
    pos_info = mt5.positions_get(ticket=ticket)
    if pos_info is None or len(pos_info) == 0:
        return False
    
    pos = pos_info[0]
    volume = pos.volume
    
    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        return False
    
    request = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": symbol,
        "volume": volume,
        "type": mt5.ORDER_TYPE_SELL,
        "price": tick.bid,
        "position": ticket,
        "deviation": 30,
        "magic": MAGIC_NUMBER,
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": mt5.ORDER_FILLING_FOK,
    }
    
    result = mt5.order_send(request)
    if result and result.retcode == mt5.TRADE_RETCODE_DONE:
        print(f"[OK] Position {ticket} closed via invalidation")
        return True
    print(f"[!] Close failed. Code: {result.retcode if result else 'N/A'}")
    return False

# --- 5. HIGH-FREQUENCY STRATEGY LOOPS ---
def run_premarket_sweep_v2():
    print("\n>>> STRATEGY: Pre-Market Liquidity Sweep (VSA Enhanced)")
    pm_high, pm_low, source = get_premarket_range_v2(SYMBOL)
    if pm_low is None: return False
    
    scan_count = 0
    start_time = time.time()
    
    while time.time() - start_time < 600:
        if not is_premarket(datetime.now().hour) and datetime.now().hour not in [14, 15]:
            return False
            
        tick = mt5.symbol_info_tick(SYMBOL)
        if tick is None: 
            time.sleep(5)
            continue
            
        # We look for price to dip slightly below the pre-market low
        sweep_threshold = pm_low * 0.9985
        
        scan_count += 1
        if scan_count % 6 == 0:
            vsa_hb = get_vsa_analysis(SYMBOL, mt5.TIMEFRAME_M1)
            smt_hb, _ = check_smt_divergence()
            print(f"[{datetime.now().strftime('%H:%M:%S')}] Price: {tick.ask:.2f} | Target: <{sweep_threshold:.2f} | Vol: {vsa_hb['signal']} (RV {vsa_hb['rv']}) | SMT: {smt_hb}")
            
        if tick.ask < sweep_threshold:
            upper, lower = pm_low + 15.0, pm_low - 20.0
            
            vsa_data = get_vsa_analysis(SYMBOL, mt5.TIMEFRAME_M1)
            triggered, pattern, conf = check_ltf_trigger_v4_advanced(SYMBOL, lower, upper, aggressive=True)
            
            if triggered and conf >= 85:
                account = mt5.account_info()
                sl = min(pm_low - 8.0, tick.ask - 15.0)
                tp_distance = abs(pm_high - tick.ask) * 0.8
                tp = tick.ask + max(tp_distance, 20.0)
                
                execute_buy_trade(
                    SYMBOL, tick.ask, sl, tp, account.balance, 
                    f"PreMkt-Sweep-{pattern}", conf, 
                    vsa_signal=vsa_data['signal'], 
                    vsa_rv=vsa_data['rv']
                )
                return True
        time.sleep(3)
    return False

def run_ema_bounce_strategy():
    print("\n>>> STRATEGY: EMA20 Bounce (High Frequency)")
    start_time = time.time()
    scan_count = 0
    
    while time.time() - start_time < 900:
        zone_low, zone_high = find_ema20_zone(SYMBOL)
        if zone_low is None:
            time.sleep(10)
            continue
            
        tick = mt5.symbol_info_tick(SYMBOL)
        scan_count += 1
        if scan_count % 10 == 0:
            vsa_hb = get_vsa_analysis(SYMBOL, mt5.TIMEFRAME_M1)
            smt_hb, _ = check_smt_divergence()
            print(f"[{datetime.now().strftime('%H:%M:%S')}] EMA Zone: {zone_low:.2f}-{zone_high:.2f} | Price: {tick.ask:.2f} | Vol: {vsa_hb['signal']} | SMT: {smt_hb}")
            
        if tick.ask <= zone_high * 1.002:
            triggered, pattern, conf = check_ltf_trigger_v4_advanced(SYMBOL, zone_low, zone_high, aggressive=True)
            if triggered and conf >= 80:
                account = mt5.account_info()
                sl = min(zone_low - 5.0, tick.ask - 15.0) 
                risk_distance = abs(tick.ask - sl) 
                tp = tick.ask + (risk_distance * 2)
                execute_buy_trade(SYMBOL, tick.ask, sl, tp, account.balance, f"EMA20-Bounce-{pattern}", conf)
                return True
        time.sleep(5)
    return False

def run_breakout_strategy():
    print("\n>>> STRATEGY: H1 Breakout")
    breakout_level = find_breakout_level(SYMBOL)
    if breakout_level is None: return False
    
    start_time = time.time()
    scan_count = 0
    
    while time.time() - start_time < 600:
        tick = mt5.symbol_info_tick(SYMBOL)
        scan_count += 1
        if scan_count % 8 == 0:
            vsa_hb = get_vsa_analysis(SYMBOL, mt5.TIMEFRAME_M1)
            smt_hb, _ = check_smt_divergence()
            print(f"[{datetime.now().strftime('%H:%M:%S')}] Price: {tick.ask:.2f} | Target: >{breakout_level:.2f} | Vol: {vsa_hb['signal']} | SMT: {smt_hb}")
            
        if tick.ask > breakout_level * 1.001:
            triggered, pattern, conf = check_ltf_trigger_v4_advanced(SYMBOL, breakout_level, breakout_level*1.005, aggressive=True)
            if triggered or conf >= 70:
                account = mt5.account_info()
                sl = breakout_level * 0.998
                tp = tick.ask + (tick.ask - sl) * 1.5
                execute_buy_trade(SYMBOL, tick.ask, sl, tp, account.balance, f"H1-Breakout-{pattern}", max(conf, 70))
                return True
        time.sleep(4)
    return False

def run_trend_fvg_strategy():
    print("\n>>> STRATEGY: Trend FVG + OB (Enhanced with Dynamic TP)")
    start_time = time.time()
    scan_count = 0
    silver_bullet_window = (15 <= datetime.now(timezone.utc).hour < 16)
    
    if silver_bullet_window:
        print("   [INFO] Silver Bullet window active - FVG strategy deprioritized")
    
    while time.time() - start_time < 900:
        if silver_bullet_window:
            break
        
        fvg_bot, fvg_top, ob_high, ob_low, vp_data = find_fvg_and_ob(SYMBOL)
        tick = mt5.symbol_info_tick(SYMBOL)
        if fvg_bot is None:
            time.sleep(10)
            continue
        
        if not check_price_above_vwap():
            time.sleep(10)
            continue
            
        vol_safe, atr, _ = check_volatility_and_chop_v2(SYMBOL)
        if not vol_safe:
            time.sleep(10)
            continue
        
        scan_count += 1
        if scan_count % 10 == 0:
            vsa_hb = get_vsa_analysis(SYMBOL, mt5.TIMEFRAME_M1)
            smt_hb, _ = check_smt_divergence()
            poc_val = vp_data.get('poc')
            vp_info = f"POC: {poc_val:.2f}" if poc_val else "No VP"
            print(f"[{datetime.now().strftime('%H:%M:%S')}] FVG: {fvg_bot:.2f}-{fvg_top:.2f} | Price: {tick.ask:.2f} | {vp_info} | Vol: {vsa_hb['signal']} | SMT: {smt_hb}")
            
        entry_zone_top, entry_zone_bot = fvg_bot + 5.0, ob_low - 5.0
        if entry_zone_bot <= tick.ask <= entry_zone_top:
            conf_boost = 10 if check_sp500_confluence_optional() else 0
            triggered, pattern, conf = check_ltf_trigger_v3_vsa(SYMBOL, entry_zone_bot, entry_zone_top, aggressive=True)
            if triggered:
                account = mt5.account_info()
                sl = ob_low - 8.0
                tp = calculate_dynamic_tp(tick.ask, sl, atr, vp_data, multiplier=2.5)
                poc_val = vp_data.get('poc')
                print(f"   -> Dynamic TP: {tp:.2f} (ATR-based, VP POC: {f'{poc_val:.2f}' if poc_val else 'N/A'})")
                execute_buy_trade(SYMBOL, tick.ask, sl, tp, account.balance, f"Trend-FVG-{pattern}", conf + conf_boost)
                return True
        time.sleep(5)
    return False

def run_counter_trend_divergence():
    print("\n>>> STRATEGY: RSI Divergence (Counter-Trend Snap-Back)")
    has_div, swing_low, rsi_val = check_bullish_divergence_v2(SYMBOL)
    if not has_div: return False
    
    start_time = time.time()
    scan_count = 0
    
    while time.time() - start_time < 600:
        tick = mt5.symbol_info_tick(SYMBOL)
        if swing_low * 0.997 <= tick.ask <= swing_low * 1.015:
            triggered, pattern, conf = check_ltf_trigger_v4_advanced(SYMBOL, swing_low*0.995, swing_low*1.02, aggressive=True)
            if triggered:
                account = mt5.account_info()
                sl = min(swing_low - 12.0, tick.ask - 15.0) 
                tp = tick.ask + 25.0  # Fixed 25 point scalp.
                execute_buy_trade(SYMBOL, tick.ask, sl, tp, account.balance, f"RSI-Div-{pattern}", conf)
                return True
                
        scan_count += 1
        if scan_count % 8 == 0:
            vsa_hb = get_vsa_analysis(SYMBOL, mt5.TIMEFRAME_M1)
            smt_hb, _ = check_smt_divergence()
            print(f"[{datetime.now().strftime('%H:%M:%S')}] Waiting near {swing_low:.2f} | Current: {tick.ask:.2f} | Vol: {vsa_hb['signal']} | SMT: {smt_hb}")
        time.sleep(5)
    return False

def run_deep_oversold_scalp_bear():
    """Aggressive Buy when price is violently stretched below M15 20 EMA"""
    print("\n>>> STRATEGY: Bear-Market Deep Oversold (EMA Snap-Back)")
    df = get_data(SYMBOL, mt5.TIMEFRAME_M15, 30)
    if df is None: return False
        
    df['ema20'] = df['close'].ewm(span=20, adjust=False).mean()
    current_price = df['close'].iloc[-1]
    current_ema = df['ema20'].iloc[-1]
    
    distance_pct = ((current_ema - current_price) / current_ema) * 100
    if distance_pct < 0.35: 
        print(f"Not stretched enough. Distance: {distance_pct:.2f}% (Need > 0.35%)")
        return False
        
    print(f"Deeply Oversold! Stretched {distance_pct:.2f}% below M15 EMA.")
    scan_count = 0
    
    while scan_count < 30: # 5 minutes max
        tick = mt5.symbol_info_tick(SYMBOL)
        triggered, pattern, conf = check_ltf_trigger_v3_vsa(SYMBOL, tick.ask - 20, tick.ask + 10, aggressive=True)
        
        if triggered and conf >= 75: 
            account = mt5.account_info()
            sl = tick.ask - 15.0  
            target_distance = min((current_ema - tick.ask) * 0.5, 30.0) 
            tp = tick.ask + target_distance
            execute_buy_trade(SYMBOL, tick.ask, sl, tp, account.balance, f"EMA-Snap-{pattern}", conf)
            return True
            
        scan_count += 1
        time.sleep(10)
    return False


def run_orb_strategy():
    """
    15-Minute Opening Range Breakout Strategy.
    Trades the NY Open ORB (14:30-14:45 UTC) breakout.
    """
    global session_data
    
    print("\n>>> STRATEGY: 15-Minute ORB (NY Open)")
    
    current_hour = datetime.now(timezone.utc).hour
    current_minute = datetime.now(timezone.utc).minute
    
    if current_hour < 14 or (current_hour == 17 and current_minute > 0):
        print(f"Not in ORB window (14:45-17:00). Current: {current_hour}:{current_minute:02d}")
        return False
    
    orb_high = session_data.get("orb_high")
    orb_low = session_data.get("orb_low")
    
    if orb_high is None or orb_low is None:
        print("ORB not yet established. Waiting for 14:30-14:45 candles...")
        return False
    
    orb_range = orb_high - orb_low
    tick = mt5.symbol_info_tick(SYMBOL)
    if tick is None:
        return False
    
    current_price = tick.ask
    price_pct = (orb_range / current_price) * 100 if current_price > 0 else 0
    
    if orb_range == 0:
        print("Invalid ORB range (high == low)")
        return False
    
    max_range_pct = 0.8
    min_range_pct = 0.2
    
    if price_pct > max_range_pct:
        print(f"ORB Range too wide: {price_pct:.2f}% (Max: {max_range_pct}%). Likely exhausted move. Skipping.")
        return False
    
    if price_pct < min_range_pct:
        print(f"ORB Range too narrow: {price_pct:.2f}% (Min: {min_range_pct}%). Noise. Skipping.")
        return False
    
    print(f"ORB Range: {orb_low:.2f} - {orb_high:.2f} ({price_pct:.2f}% of price)")
    
    if current_price <= orb_high:
        print(f"Price ({current_price:.2f}) not above ORB High ({orb_high:.2f}). Waiting...")
        return False
    
    vol_pass, current_vol, avg_vol = get_orb_volume_filter(SYMBOL)
    print(f"Volume Check: Current={current_vol:.0f} | Avg={avg_vol:.0f} | Threshold=130%")
    
    if not vol_pass:
        print(f"Volume insufficient: {current_vol/avg_vol*100:.0f}% of average (Need >130%)")
    
    upper_zone = orb_high + 5.0
    lower_zone = orb_high - 10.0
    
    triggered, pattern, conf = check_ltf_trigger_v4_advanced(SYMBOL, lower_zone, upper_zone, aggressive=True)
    
    if not triggered or conf < 75:
        print(f"No valid M1 trigger above ORB. Confidence: {conf}")
        return False
    
    if not vol_pass:
        print(f"Volume filter failed. Reducing confidence.")
        conf = int(conf * 0.8)
    
    account = mt5.account_info()
    
    sl = orb_high - (orb_range * 0.25)
    tp = orb_high + (orb_range * 0.5)
    
    print(f"ORB Breakout Trade Setup:")
    print(f"   Entry: {current_price:.2f} | SL: {sl:.2f} | TP: {tp:.2f}")
    print(f"   ORB Range: {orb_range:.2f} | TP Projection: {orb_range * 0.5:.2f}")
    
    execute_buy_trade(
        SYMBOL, current_price, sl, tp, account.balance,
        f"ORB-15Min-{pattern}", conf
    )
    return True


def run_gap_fill_strategy():
    """
    Tiny Gap-Down Fill Strategy (14:00-15:30 UTC)
    
    Logic:
    1. Detect Gap-Down at NY open (prior_close > today_open)
    2. Filter by gap size (< 0.3x ATR = tradeable, > 0.7x ATR = skip)
    3. Inside Range check (open within prior day H-L)
    4. Entry on M1 bullish confirmation
    5. TP at prior close, SL at entry - 15 pts
    
    Statistics: ~85% of NQ gap fills occur within first 2.5 hours
    """
    global session_data
    
    print("\n>>> STRATEGY: Tiny Gap-Down Fill (14:00-15:30 UTC)")
    
    current_hour = datetime.now(timezone.utc).hour
    current_minute = datetime.now(timezone.utc).minute
    
    if not (14 <= current_hour < 15) or (current_hour == 15 and current_minute > 30):
        return False
    
    prior_close = session_data.get("prior_close")
    prior_high = session_data.get("prior_high")
    prior_low = session_data.get("prior_low")
    gap_direction = session_data.get("gap_direction")
    gap_size = session_data.get("gap_size")
    
    if prior_close is None or gap_direction is None:
        print("Gap analysis not yet completed. Waiting...")
        analyze_gap(SYMBOL)
        return False
    
    if gap_direction != "DOWN":
        print(f"No Gap-Down detected (Gap Direction: {gap_direction})")
        return False
    
    vol_safe, atr, _ = check_volatility_and_chop_v2(SYMBOL)
    if not vol_safe:
        print("Volatility check failed")
        return False
    
    gap_pct_of_atr = (gap_size / atr) if atr > 0 else 999
    
    if gap_pct_of_atr > 0.7:
        print(f"[X] Gap too large: {gap_size:.2f} pts ({gap_pct_of_atr:.1%} of ATR). Trend-away day likely. Skipping.")
        return False
    
    if gap_pct_of_atr > 0.3:
        print(f"[!] Medium gap: {gap_size:.2f} pts ({gap_pct_of_atr:.1%} of ATR). Proceeding with caution...")
    
    inside_range = prior_low <= session_data.get("current_open", prior_close) <= prior_high if prior_high and prior_low else True
    if not inside_range:
        print(f"[!] Gap opened outside prior range. Prior H:{prior_high:.2f} L:{prior_low:.2f}")
    
    tick = mt5.symbol_info_tick(SYMBOL)
    if tick is None:
        return False
    
    current_price = tick.ask
    entry_price = current_price
    
    df_m1 = get_data(SYMBOL, mt5.TIMEFRAME_M1, 5)
    if df_m1 is None or len(df_m1) < 2:
        return False
    
    latest_candle = df_m1.iloc[-1]
    prev_candle = df_m1.iloc[-2]
    
    m1_bullish = latest_candle['close'] > latest_candle['open']
    prev_bullish = prev_candle['close'] > prev_candle['open']
    
    if not m1_bullish:
        print(f"Waiting for bullish M1 candle... Current: {latest_candle['close']:.2f} vs Open: {latest_candle['open']:.2f}")
        return False
    
    if not prev_bullish and latest_candle['close'] < latest_candle['high'] * 1.001:
        print("First candle not convincingly bullish. Waiting...")
        return False
    
    current_weekday = datetime.now(timezone.utc).weekday()
    base_confidence = 80
    
    if current_weekday == 1:
        base_confidence += 15
        print("📅 Tuesday boost applied (+15% confidence)")
    
    if inside_range:
        base_confidence += 5
        print("📍 Inside Range boost applied (+5% confidence)")
    
    if gap_pct_of_atr < 0.2:
        base_confidence += 10
        print("📏 Tiny gap boost applied (+10% confidence)")
    
    sl = entry_price - 15.0
    tp = prior_close
    
    risk_distance = abs(entry_price - sl)
    reward_distance = abs(tp - entry_price)
    rr_ratio = reward_distance / risk_distance if risk_distance > 0 else 0
    
    print(f"\nGap Fill Trade Setup:")
    print(f"   Prior Close (TP): {prior_close:.2f}")
    print(f"   Gap Size: {gap_size:.2f} pts ({gap_pct_of_atr:.1%} of ATR)")
    print(f"   Entry: {entry_price:.2f} | SL: {sl:.2f} | TP: {tp:.2f}")
    print(f"   R:R Ratio: 1:{rr_ratio:.1f}")
    print(f"   Confidence: {base_confidence}%")
    
    account = mt5.account_info()
    
    execute_buy_trade(
        SYMBOL, entry_price, sl, tp, account.balance,
        f"GapFill-{current_weekday_name(current_weekday)}", base_confidence
    )
    return True


def current_weekday_name(weekday):
    days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    return days[weekday] if 0 <= weekday < len(days) else "Unknown"


def check_m5_reclaim_candle(symbol, vwap):
    """
    Checks if the most recent M5 candle has closed above VWAP.
    Returns: (is_reclaim, reclaim_low, reclaim_close)
    """
    df = get_data(symbol, mt5.TIMEFRAME_M5, 3)
    if df is None or len(df) < 2:
        return False, None, None
    
    latest = df.iloc[-1]
    prev = df.iloc[-2]
    
    candle_low = float(latest['low'])
    candle_close = float(latest['close'])
    candle_open = float(latest['open'])
    
    prev_close = float(prev['close'])
    prev_open = float(prev['open'])
    
    was_below_prev = prev_close < vwap if prev_close and prev_open else False
    is_reclaim = candle_close > vwap and was_below_prev
    
    return is_reclaim, candle_low, candle_close


def run_vwap_reclaim_strategy():
    """
    VWAP Reclaim Buy Strategy
    
    Logic:
    1. Price must have been below VWAP for >= 120 cumulative minutes
    2. M5 candle closes above VWAP (reclaim candle)
    3. Reclaim candle RV > 1.3 (130% of 20-bar avg)
    4. Trend bias: RECOVERY or better (not STRONG_BEAR)
    
    This strategy bypasses the global VWAP filter as it's the ONLY entry
    allowed while price is crossing VWAP from below.
    """
    global session_data
    
    print("\n>>> STRATEGY: VWAP Reclaim (Crossing VWAP from Below)")
    
    vwap = session_data.get("vwap")
    minutes_below = session_data.get("minutes_below_vwap", 0)
    reclaim_fired = session_data.get("reclaim_fired_today", False)
    
    if vwap is None:
        print("VWAP not calculated yet")
        return False
    
    if reclaim_fired:
        print("VWAP Reclaim already fired today. Waiting for next session.")
        return False
    
    MIN_BELOW_MINUTES = 120
    
    if minutes_below < MIN_BELOW_MINUTES:
        print(f"Price below VWAP for {minutes_below:.0f} mins (Need {MIN_BELOW_MINUTES}+ mins)")
        return False
    
    tick = mt5.symbol_info_tick(SYMBOL)
    if tick is None:
        return False
    
    current_price = tick.ask
    
    if current_price <= vwap:
        print(f"Price ({current_price:.2f}) still below VWAP ({vwap:.2f}). Waiting...")
        return False
    
    is_reclaim, reclaim_low, reclaim_close = check_m5_reclaim_candle(SYMBOL, vwap)
    
    if not is_reclaim:
        print(f"No reclaim candle detected. Price above VWAP but candle hasn't closed above.")
        return False
    
    vsa_reclaim = get_vsa_analysis(SYMBOL, mt5.TIMEFRAME_M5, lookback=20)
    rv = vsa_reclaim.get('rv', 1.0)
    
    if rv < 1.3:
        print(f"Volume insufficient on reclaim candle. RV: {rv:.2f} (Need >1.3)")
        return False
    
    trend_bias, trend_score = get_trend_bias(SYMBOL)
    
    if trend_bias == "BEAR" and trend_score < 30:
        print(f"Trend too bearish ({trend_bias}, {trend_score}). Need RECOVERY or better.")
        return False
    
    vol_safe, atr, _ = check_volatility_and_chop_v2(SYMBOL)
    if not vol_safe:
        print("Volatility check failed")
        return False
    
    fvg_bot, fvg_top, ob_high, ob_low, vp_data = find_fvg_and_ob(SYMBOL)
    
    sl = min(reclaim_low - 5.0, current_price - 30.0)
    tp = calculate_dynamic_tp(current_price, sl, atr, vp_data, multiplier=2.5)
    
    sl_distance = abs(current_price - sl)
    tp_distance = abs(tp - current_price)
    rr_ratio = tp_distance / sl_distance if sl_distance > 0 else 0
    
    base_confidence = 85
    if rv > 1.5:
        base_confidence += 10
        print("[STAT] High volume reclaim (+10% confidence)")
    
    if trend_bias in ["STRONG_BULL", "WEAK_BULL"]:
        base_confidence += 5
        print("[UP] Bullish trend alignment (+5% confidence)")
    
    if minutes_below > 180:
        base_confidence += 5
        print(f"⏰ Extended below-VWAP time (+5% confidence)")
    
    print(f"\nVWAP Reclaim Trade Setup:")
    print(f"   VWAP Level: {vwap:.2f}")
    print(f"   Time Below VWAP: {minutes_below:.0f} mins")
    print(f"   Reclaim Candle: Low={reclaim_low:.2f}, Close={reclaim_close:.2f}")
    print(f"   Entry: {current_price:.2f} | SL: {sl:.2f} | TP: {tp:.2f}")
    print(f"   R:R Ratio: 1:{rr_ratio:.1f} | Confidence: {base_confidence}%")
    
    session_data["reclaim_fired_today"] = True
    
    account = mt5.account_info()
    
    execute_buy_trade(
        SYMBOL, current_price, sl, tp, account.balance,
        f"VWAP-Reclaim", base_confidence,
        vsa_signal=vsa_reclaim.get('signal', 'NONE'),
        vsa_rv=rv
    )
    return True


def check_amd_sweep_and_bos(symbol, asia_low):
    """
    AMD Sweep Detection and BOS Confirmation.
    Returns: (sweep_detected, sweep_low, sweep_high, bos_confirmed, bos_level)
    """
    df_m5 = get_data(symbol, mt5.TIMEFRAME_M5, 50)
    if df_m5 is None or len(df_m5) < 20:
        return False, None, None, False, None
    
    current_hour = datetime.now(timezone.utc).hour
    london_df = df_m5[(df_m5['time'].dt.hour >= 6) & (df_m5['time'].dt.hour < 12)]
    
    if london_df.empty:
        return False, None, None, False, None
    
    sweep_low = london_df['low'].min()
    sweep_high = london_df['high'].max()
    
    sweep_detected = sweep_low < asia_low
    
    if not sweep_detected:
        return False, None, None, False, None
    
    swing_highs = []
    for i in range(2, len(london_df) - 2):
        idx = london_df.index[i]
        local_idx = df_m5.index.get_loc(idx)
        if (df_m5['high'].iloc[local_idx] > df_m5['high'].iloc[local_idx - 1] and 
            df_m5['high'].iloc[local_idx] > df_m5['high'].iloc[local_idx - 2] and
            df_m5['high'].iloc[local_idx] > df_m5['high'].iloc[local_idx + 1] and 
            df_m5['high'].iloc[local_idx] > df_m5['high'].iloc[local_idx + 2]):
            swing_highs.append(float(df_m5['high'].iloc[local_idx]))
    
    if len(swing_highs) < 2:
        return sweep_detected, sweep_low, sweep_high, False, None
    
    recent_swing = max(swing_highs[-3:]) if len(swing_highs) >= 3 else max(swing_highs)
    prev_swing = max(swing_highs[:-1]) if len(swing_highs) > 1 else None
    
    current_close = float(df_m5['close'].iloc[-1])
    bos_confirmed = current_close > recent_swing and prev_swing is not None
    
    return sweep_detected, sweep_low, sweep_high, bos_confirmed, recent_swing


def run_amd_manipulation_strategy():
    """
    AMD (Accumulation, Manipulation, Distribution) Strategy - Asia/London Sweep
    
    Logic:
    1. Asia Low established (00:00-06:00 UTC)
    2. London session (06:00-12:00 UTC) - Price sweeps below Asia Low
    3. After sweep, price makes BOS (breaks above recent swing high)
    4. Enter on BOS confirmation
    
    Trade Management:
    - SL: 5-8 points below manipulation wick low
    - TP1: Asia High (liquidity draw)
    - TP2: Entry + ATR or Daily POC
    
    Trend Filter: RECOVERY or WEAK_BULL only
    """
    global session_data
    
    print("\n>>> STRATEGY: AMD Manipulation Sweep (Asia/London)")
    
    current_hour = datetime.now(timezone.utc).hour
    
    if not (6 <= current_hour < 12):
        return False
    
    asia_low = session_data.get("asia_low")
    asia_high = session_data.get("asia_high")
    
    if asia_low is None or asia_high is None:
        print("Asia range not yet established")
        return False
    
    if session_data.get("amd_fired_today"):
        print("AMD trade already taken today")
        return False
    
    trend_bias, trend_score = get_trend_bias(SYMBOL)
    
    if trend_bias not in ["RECOVERY", "WEAK_BULL"]:
        print(f"AMD blocked: Trend is {trend_bias} ({trend_score}). Need RECOVERY or WEAK_BULL.")
        return False
    
    tick = mt5.symbol_info_tick(SYMBOL)
    if tick is None:
        return False
    
    current_price = tick.ask
    
    sweep_detected, sweep_low, sweep_high, bos_confirmed, bos_level = check_amd_sweep_and_bos(SYMBOL, asia_low)
    
    if not sweep_detected:
        session_data["amd_in_sweep_phase"] = False
        print(f"Waiting for manipulation sweep... Price: {current_price:.2f} | Asia Low: {asia_low:.2f}")
        return False
    
    session_data["amd_sweep_low"] = sweep_low
    session_data["amd_sweep_high"] = sweep_high
    session_data["amd_sweep_detected"] = True
    session_data["amd_in_sweep_phase"] = True
    
    if not bos_confirmed:
        print(f"[SCAN] Sweep Detected: Price swept to {sweep_low:.2f} (below Asia Low {asia_low:.2f})")
        print(f"   -> Waiting for BOS confirmation above {f'{bos_level:.2f}' if bos_level else 'swing high'}...")
        return False
    
    print(f"[OK] BOS CONFIRMED: Price broke above {bos_level:.2f}")
    
    vol_safe, atr, _ = check_volatility_and_chop_v2(SYMBOL)
    if not vol_safe:
        print("Volatility check failed")
        return False
    
    vsa = get_vsa_analysis(SYMBOL, mt5.TIMEFRAME_M5)
    
    manipulation_wick_low = sweep_low
    
    sl = manipulation_wick_low - 6.0
    
    tp1 = asia_high
    tp2 = current_price + atr
    
    vp_data = get_volume_profile_poc(get_data(SYMBOL, mt5.TIMEFRAME_M15, 50), 50)
    if vp_data and vp_data.get('poc') and vp_data['poc'] > current_price:
        tp2 = min(tp2, vp_data['poc'] + 5.0)
    
    tp = tp1
    
    sl_distance = abs(current_price - sl)
    tp1_distance = abs(tp1 - current_price)
    tp2_distance = abs(tp2 - current_price)
    
    rr_ratio = tp1_distance / sl_distance if sl_distance > 0 else 0
    
    base_confidence = 80
    
    if sweep_low < asia_low * 0.995:
        base_confidence += 10
        print("💎 Deep sweep detected (+10% confidence)")
    
    if vsa.get('signal') == "CONFIRMED_MOMENTUM":
        base_confidence += 5
        print("[STAT] Volume confirmation (+5% confidence)")
    
    if vsa.get('rv', 1.0) > 1.3:
        base_confidence += 5
        print("[UP] High relative volume (+5% confidence)")
    
    print(f"\nAMD Manipulation Trade Setup:")
    print(f"   Asia Range: {asia_low:.2f} - {asia_high:.2f}")
    print(f"   Sweep Low: {sweep_low:.2f} | BOS Level: {f'{bos_level:.2f}' if bos_level else 'N/A'}")
    print(f"   Entry: {current_price:.2f} | SL: {sl:.2f} | TP1: {tp1:.2f} | TP2: {tp2:.2f}")
    print(f"   R:R Ratio (TP1): 1:{rr_ratio:.1f} | Confidence: {base_confidence}%")
    
    session_data["amd_fired_today"] = True
    
    account = mt5.account_info()
    
    execute_buy_trade(
        SYMBOL, current_price, sl, tp, account.balance,
        f"AMD-Sweep", base_confidence,
        vsa_signal=vsa.get('signal', 'NONE'),
        vsa_rv=vsa.get('rv', 1.0)
    )
    return True


def check_market_structure_shift(symbol, lookback=20):
    """
    Detects Market Structure Shift (BOS) - break of previous swing high.
    Returns: (has_bos, bos_level, displacement_high)
    """
    df = get_data(symbol, mt5.TIMEFRAME_M5, lookback)
    if df is None or len(df) < 10:
        return False, None, None
    
    swing_highs = []
    for i in range(2, len(df) - 2):
        if (df['high'].iloc[i] > df['high'].iloc[i-1] and 
            df['high'].iloc[i] > df['high'].iloc[i-2] and
            df['high'].iloc[i] > df['high'].iloc[i+1] and 
            df['high'].iloc[i] > df['high'].iloc[i+2]):
            swing_highs.append(df['high'].iloc[i])
    
    if len(swing_highs) < 2:
        return False, None, None
    
    recent_high = max(df['high'].iloc[-5:])
    prev_high = max(swing_highs[:-1]) if len(swing_highs) > 1 else None
    
    if prev_high and recent_high > prev_high:
        return True, recent_high, prev_high
    
    return False, None, None


def find_displacement_fvg(symbol, displacement_start_idx):
    """
    Find FVG created by displacement move (for Silver Bullet).
    """
    df = get_data(symbol, mt5.TIMEFRAME_M5, 30)
    if df is None or len(df) < displacement_start_idx + 3:
        return None, None
    
    for i in range(len(df) - 1, max(3, displacement_start_idx), -1):
        if df['low'].iloc[i] > df['high'].iloc[i-2]:
            fvg_top = df['high'].iloc[i-2]
            fvg_bot = df['low'].iloc[i]
            return fvg_bot, fvg_top
    return None, None


def run_silver_bullet_strategy():
    """
    ICT Silver Bullet Strategy (15:00-16:00 UTC)
    
    Logic:
    1. Detect Liquidity Sweep: Price < Asia Low OR ORB Low
    2. Confirm Market Structure Shift (BOS) on M5
    3. Wait for retracement into the FVG created by displacement
    4. Enter on M1 confirmation with FVG zone
    
    SL: Below the manipulation wick
    TP: Nearest major liquidity (Asia/ORB High, Daily POC, or VAH)
    """
    global session_data
    
    print("\n>>> STRATEGY: ICT Silver Bullet (15:00-16:00 UTC)")
    
    start_time = time.time()
    scan_count = 0
    
    while time.time() - start_time < 3600:
        current_hour = datetime.now(timezone.utc).hour
        current_minute = datetime.now(timezone.utc).minute
        
        if not (15 <= current_hour < 16):
            print("Outside Silver Bullet window (15:00-16:00)")
            return False
        
        tick = mt5.symbol_info_tick(SYMBOL)
        if tick is None:
            time.sleep(5)
            continue
        
        current_price = tick.ask
        asia_high = session_data.get("asia_high")
        asia_low = session_data.get("asia_low")
        orb_high = session_data.get("orb_high")
        orb_low = session_data.get("orb_low")
        vwap = session_data.get("vwap")
        
        if asia_low is None and orb_low is None:
            time.sleep(5)
            continue
        
        sweep_target = min(asia_low, orb_low) if (asia_low and orb_low) else (asia_low or orb_low)
        sweep_threshold = sweep_target * 0.999 if sweep_target else None
        
        scan_count += 1
        if scan_count % 6 == 0:
            print(f"[{datetime.now().strftime('%H:%M:%S')}] Scanning for Silver Bullet setup... Price: {current_price:.2f}")
        
        if sweep_threshold and current_price < sweep_threshold:
            print(f"[SCAN] Liquidity Sweep Detected: Price {current_price:.2f} < {sweep_target:.2f}")
            
            has_bos, bos_level, prev_high = check_market_structure_shift(SYMBOL)
            
            if has_bos:
                print(f"[OK] Market Structure Shift Confirmed: BOS at {bos_level:.2f} (Prev: {prev_high:.2f})")
                
                fvg_bot, fvg_top = find_displacement_fvg(SYMBOL, 5)
                
                if fvg_bot is None:
                    print("No FVG found from displacement move - scanning...")
                    fvg_bot, fvg_top, _, _, vp_data = find_fvg_and_ob(SYMBOL, mt5.TIMEFRAME_M5, 30)
                else:
                    vp_data = get_volume_profile_poc(get_data(SYMBOL, mt5.TIMEFRAME_M5, 50), 50)
                
                if fvg_bot is None:
                    print("No FVG zone available for entry")
                    time.sleep(10)
                    continue
                
                print(f"FVG Zone for Silver Bullet Entry: {fvg_bot:.2f} - {fvg_top:.2f}")
                
                entry_zone_bot = fvg_bot - 3.0
                entry_zone_top = fvg_top + 3.0
                
                if not (entry_zone_bot <= current_price <= entry_zone_top):
                    print(f"Price not in FVG zone. Waiting for retracement...")
                    time.sleep(5)
                    continue
                
                triggered, pattern, conf = check_ltf_trigger_v4_advanced(
                    SYMBOL, entry_zone_bot, entry_zone_top, aggressive=True
                )
                
                if not triggered or conf < 80:
                    print(f"No valid M1 trigger in FVG. Confidence: {conf}")
                    time.sleep(5)
                    continue
                
                vol_safe, atr, _ = check_volatility_and_chop_v2(SYMBOL)
                
                sl_wick_buffer = 10.0
                sl = min(asia_low, orb_low) - sl_wick_buffer if (asia_low and orb_low) else fvg_bot - sl_wick_buffer
                
                tp_targets = []
                if vwap: tp_targets.append(("VWAP", vwap))
                if orb_high: tp_targets.append(("ORB High", orb_high))
                if asia_high: tp_targets.append(("Asia High", asia_high))
                if vp_data and vp_data.get('vah'): tp_targets.append(("VAH", vp_data['vah']))
                if vp_data and vp_data.get('poc'): tp_targets.append(("POC", vp_data['poc']))
                
                tp = min([t[1] for t in tp_targets]) if tp_targets else (current_price + atr * 2.5)
                
                tp_label = ", ".join([f"{name}: {val:.2f}" for name, val in tp_targets]) if tp_targets else f"ATR*2.5"
                print(f"Silver Bullet TP Targets: {tp_label}")
                
                account = mt5.account_info()
                
                print(f"Silver Bullet Trade Setup:")
                print(f"   Entry: {current_price:.2f} | SL: {sl:.2f} | TP: {tp:.2f}")
                print(f"   Pattern: {pattern} | Confidence: {conf}")
                
                execute_buy_trade(
                    SYMBOL, current_price, sl, tp, account.balance,
                    f"Silver-Bullet-{pattern}", conf
                )
                return True
            else:
                print(f"⏳ Sweep detected but no BOS confirmed yet. Scanning...")
        else:
            if scan_count % 12 == 0:
                print(f"Waiting for liquidity sweep... Price: {current_price:.2f}, Target: <{f'{sweep_threshold:.2f}' if sweep_threshold else 'N/A'}")
        
        time.sleep(5)
    
    print("Silver Bullet window closed (16:00 UTC)")
    return False

# --- 5. MASTER CONTROL LOOP ---
def reset_daily_stats_if_needed():
    global daily_stats
    today = datetime.now().date()
    if today != daily_stats["date"]:
        daily_stats = {"date": today, "trade_count": 0, "last_trade_profit": 0.0, "consecutive_losses": 0}
        print(f"\n📅 New day detected. Stats reset.")

def check_trading_pause():
    global daily_stats
    if daily_stats["trade_count"] >= MAX_DAILY_TRADES:
        print(f"\n⛔ Max daily trades ({MAX_DAILY_TRADES}) reached. Pausing.")
        return True, "MAX_DAILY_TRADES"
        
    if daily_stats["last_trade_profit"] < 0 and daily_stats["consecutive_losses"] > 0:
        print(f"\n⏸️ Cooldown after loss. Waiting {COOLDOWN_AFTER_LOSS_MIN} minutes...")
        time.sleep(COOLDOWN_AFTER_LOSS_MIN * 60)
        daily_stats["last_trade_profit"] = 0.0
        return False, "COOLDOWN_COMPLETE"
        
    if daily_stats["consecutive_losses"] >= 2:
        print(f"\n⛔ 2+ consecutive losses. Pausing for 30 minutes.")
        time.sleep(1800)
        daily_stats["consecutive_losses"] = 0 
        return False, "EXTENDED_BREAK_COMPLETE"
        
    return False, "READY"

def master_control_aggressive():
    print("=" * 60)
    print(">>> USTEC BUY-ONLY BOT v1.4 (News Filter + AMD + All Strategies)")
    print("=" * 60)
    
    if not mt5.initialize():
        print("[X] MT5 initialization failed")
        return
    print("[OK] Connected to MT5\n")
    
    # V1.4: Fetch economic calendar on startup
    fetch_economic_calendar()
    
    # V1.4: Start the remote command listener
    start_command_listener()
    print("[OK] Remote Command Listener active\n")
    
    while True:
        # V1.4: Push telemetry to Dashboard
        broadcast_state(status="SCANNING" if GLOBAL_TRADING_ENABLED else "REMOTE_PAUSE")
        
        try:
            # Check if trading is disabled remotely
            if not GLOBAL_TRADING_ENABLED:
                broadcast_state(status="REMOTE_PAUSE")
                time.sleep(5)
                continue
                
            reset_daily_stats_if_needed()
            
            # V1.4: Initialize defaults for dashboard (avoid NameError)
            smt_type = "NEUTRAL"
            vsa_context = {"signal": "NEUTRAL", "rv": 1.0}
            
            # V1.4: Refresh news calendar periodically
            fetch_economic_calendar()
            
            # V1.4: NEWS BLACKOUT CHECK (before any strategy evaluation)
            in_blackout, blackout_event, mins_until, secs_remaining = is_in_news_blackout()
            
            # BROADCAST SCAN STATE
            broadcast_state(
                status="NEWS_PAUSE" if in_blackout else "SCANNING",
                confidence=50, # Default for scanning
                smt=smt_type,
                vsa=vsa_context,
                news_info={"in_blackout": in_blackout, "event": blackout_event, "secs_remaining": secs_remaining}
            )

            if in_blackout:
                wait_time = min(secs_remaining, 60)  # Re-check every 60s max
                if mins_until > 0:
                    print(f"\n\U0001f6d1 [NEWS BLACKOUT] {blackout_event} in {mins_until:.0f} minutes!")
                    print(f"   -> No trades until {NEWS_BUFFER_AFTER_MIN} min after event. Sleeping {wait_time:.0f}s...")
                else:
                    print(f"\n\U0001f6d1 [NEWS BLACKOUT] {blackout_event} released {abs(mins_until):.0f} min ago.")
                    print(f"   -> Waiting for post-news volatility to settle. Sleeping {wait_time:.0f}s...")
                
                # Send Discord alert (once per blackout)
                if not news_state.get("blackout_notified") or news_state.get("last_blackout_event") != blackout_event:
                    send_discord_notification(
                        f"\U0001f6d1 News Blackout Active",
                        f"**Event:** {blackout_event}\n"
                        f"**Time Until Event:** {mins_until:.0f} min\n"
                        f"**Blackout Ends In:** {secs_remaining/60:.0f} min\n"
                        f"All trading is paused.",
                        color=0xFFA500  # Orange
                    )
                    news_state["blackout_notified"] = True
                    news_state["last_blackout_event"] = blackout_event
                
                time.sleep(wait_time)
                continue
            else:
                # Reset blackout notification state when not in blackout
                if news_state.get("blackout_notified"):
                    send_discord_notification(
                        f"\u2705 News Blackout Ended",
                        f"**Event:** {news_state.get('last_blackout_event', 'Unknown')}\n"
                        f"Trading has resumed.",
                        color=0x00FF00  # Green
                    )
                    news_state["blackout_notified"] = False
                
                # Log upcoming event warning (if within 60 min)
                if blackout_event and mins_until > 0:
                    print(f"   \u26a0\ufe0f [NEWS WARNING] {blackout_event} in {mins_until:.0f} min (blackout starts in {mins_until - NEWS_BUFFER_BEFORE_MIN:.0f} min)")
            
            should_pause, pause_reason = check_trading_pause()
            if should_pause:
                time.sleep(300)
                continue
                
            active_positions = mt5.positions_get(symbol=SYMBOL)
            bot_positions = [p for p in active_positions if p.magic == MAGIC_NUMBER] if active_positions else []
            if bot_positions:
                print(f"[{datetime.now().strftime('%H:%M:%S')}] Position active for this bot ({MAGIC_NUMBER}). Monitoring...")
                time.sleep(30)
                continue
            
            update_session_data(SYMBOL)
            
            current_time = datetime.now(timezone.utc)
            hour = current_time.hour
            minute = current_time.minute
            in_window, window_name = is_in_trading_window(hour)
            is_pm = is_premarket(hour)
            is_ny_open = (14 <= hour < 17)
            is_silver_bullet_window = (15 <= hour < 16)
            is_gap_fill_window = (14 <= hour < 15) or (hour == 15 and minute <= 30)
            is_london_window = (6 <= hour < 12)
            
            trend_bias, trend_score = get_trend_bias(SYMBOL)
            vol_safe, atr, atr_trend = check_volatility_and_chop_v2(SYMBOL)
            spread_ok, spread = is_spread_acceptable(SYMBOL, atr)
            vwap = session_data.get("vwap")
            vwap_ok = check_price_above_vwap()
            minutes_below = session_data.get("minutes_below_vwap", 0)
            
            vsa_context = get_vsa_analysis(SYMBOL, mt5.TIMEFRAME_M5)
            smt_type, _ = check_smt_divergence()
            
            vwap_str = f"{vwap:.2f}" if vwap else "N/A"
            print(f"\n[{current_time.strftime('%H:%M:%S')}] Window: {window_name or 'NONE'} | "
                  f"Bias: {trend_bias} ({trend_score}) | ATR: {atr:.1f} ({atr_trend}) | Spread: {spread:.2f}\n"
                  f"   -> VWAP: {vwap_str} | Above: {vwap_ok} | Time Below: {minutes_below:.0f}min | VSA: {vsa_context['signal']} (RV: {vsa_context['rv']}) | SMT: {smt_type}")
            
            if session_data.get("orb_established"):
                orb_h = session_data.get("orb_high")
                orb_l = session_data.get("orb_low")
                print(f"   -> ORB: {orb_l:.2f} - {orb_h:.2f}")
            
            if session_data.get("asia_high"):
                asia_h = session_data.get("asia_high")
                asia_l = session_data.get("asia_low")
                print(f"   -> Asia: {asia_l:.2f} - {asia_h:.2f}")
            
            if session_data.get("gap_direction"):
                gap_dir = session_data.get("gap_direction")
                gap_size = session_data.get("gap_size")
                prior_close = session_data.get("prior_close")
                print(f"   -> Gap: {gap_dir} {gap_size:.2f}pts | Prior Close: {f'{prior_close:.2f}' if prior_close else 'N/A'}")
            
            amd_status = "Not Detected"
            if session_data.get("amd_sweep_detected"):
                amd_status = f"Sweep Low: {session_data.get('amd_sweep_low', 0):.2f}"
            if session_data.get("amd_fired_today"):
                amd_status = "TRADED"
            print(f"   -> AMD: {amd_status}")
            
            if trend_bias == "UNKNOWN":
                print("[X] Need H1 History Data! Please open MT5, view USTEC on H1 chart, and scroll back.")
                time.sleep(60)
                continue
            
            if not vol_safe:
                print("[X] Volatility outside safe range")
                time.sleep(60)
                continue
                
            if not spread_ok:
                print("[X] Spread too high")
                time.sleep(30)
                continue
                 
            if not in_window and not is_pm:
                print("⏸️ Outside trading windows")
                time.sleep(120)
                continue
            
            trade_taken = False
            
            if not vwap_ok and is_ny_open:
                print(f"⛔ Price below VWAP. Checking for VWAP Reclaim opportunity...")
                reclaim_possible = (minutes_below >= 120 and not session_data.get("reclaim_fired_today", False))
                if reclaim_possible:
                    print("[VWAP RECLAIM] Price crossing - checking for reclaim setup...")
                    trade_taken = run_vwap_reclaim_strategy()
                    if trade_taken:
                        print("[OK] VWAP Reclaim triggered!")
                else:
                    print(f"⛔ Price ({mt5.symbol_info_tick(SYMBOL).ask:.2f}) below VWAP ({vwap:.2f}). Holding until price recovers or reclaim setup forms.")
                    time.sleep(30)
                    continue
            
            if not trade_taken and is_london_window and not session_data.get("amd_fired_today", False):
                print("\n[PRIORITY 3] AMD Manipulation Scanner (06:00-12:00 UTC)")
                trade_taken = run_amd_manipulation_strategy()
            
            if not trade_taken and is_gap_fill_window:
                print("\n[PRIORITY -1] Gap Fill Window Active (14:00-15:30 UTC)")
                trade_taken = run_gap_fill_strategy()
            
            if not trade_taken and is_silver_bullet_window:
                print("\n[PRIORITY 0] Silver Bullet Window Active (15:00-16:00 UTC)")
                trade_taken = run_silver_bullet_strategy()
                
                if not trade_taken and vwap_ok:
                    print("[FALLBACK] Silver Bullet not triggered - checking standard FVG...")
                    trade_taken = run_trend_fvg_strategy()
            
            if not trade_taken and is_ny_open and session_data.get("orb_established") and vwap_ok:
                trade_taken = run_orb_strategy()
            
            if not trade_taken and is_pm and trend_bias in ["STRONG_BULL", "WEAK_BULL", "RECOVERY"]:
                if vwap_ok or not is_ny_open:
                    trade_taken = run_premarket_sweep_v2()
                 
            if not trade_taken and trend_bias in ["STRONG_BULL", "WEAK_BULL"]:
                if vwap_ok and not is_silver_bullet_window:
                    if trend_score >= 80: trade_taken = run_trend_fvg_strategy()
                    if not trade_taken: trade_taken = run_breakout_strategy()
                    if not trade_taken: trade_taken = run_ema_bounce_strategy()
                
            if not trade_taken and trend_bias == "RECOVERY":
                if vwap_ok:
                    trade_taken = run_counter_trend_divergence()
                    if not trade_taken: trade_taken = run_ema_bounce_strategy()
                
            if not trade_taken and trend_bias == "BEAR":
                if is_pm or hour in [14, 15]:
                    if vwap_ok:
                        trade_taken = run_premarket_sweep_v2()
                if not trade_taken and vwap_ok:
                    trade_taken = run_counter_trend_divergence()
                if not trade_taken and vwap_ok:
                    trade_taken = run_deep_oversold_scalp_bear()
                    
            if trade_taken:
                print(f"\n[OK] Trade completed. Daily count: {daily_stats['trade_count']}/{MAX_DAILY_TRADES}")
                time.sleep(30)
            else:
                print(f"\n⏸️ No setup found. Rechecking in 20s...")
                time.sleep(20)
                
        except KeyboardInterrupt:
            print("\n\n🛑 Shutdown requested by user")
            break
        except Exception as e:
            print(f"\n[X] Error in main loop: {e}")
            time.sleep(60)
            
    print("\n🔌 Shutting down MT5 connection...")
    mt5.shutdown()

if __name__ == "__main__":
    try:
        master_control_aggressive()
    except Exception as e:
        print(f"\n[!] Fatal error: {e}")
        mt5.shutdown()
