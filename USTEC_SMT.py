import MetaTrader5 as mt5
import pandas as pd
import numpy as np
import time
import math
import csv
import os
import requests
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
        print(f"⚠️ Failed to send Discord notification: {e}")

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
            print(f"   🛡️ Setup Ignored: {pattern} detected, but VSA shows NO_DEMAND (RV: {vsa['rv']}).")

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

def find_fvg_and_ob(symbol):
    df = get_data(symbol, mt5.TIMEFRAME_M15, 50)
    if df is None or len(df) < 10:
        return None, None, None, None
    
    for i in range(len(df)-1, 3, -1):
        if df['low'].iloc[i] > df['high'].iloc[i-2]:
            fvg_top = df['high'].iloc[i-2]
            fvg_bot = df['low'].iloc[i]
            
            for j in range(i-2, max(0, i-8), -1):
                if df['close'].iloc[j] < df['open'].iloc[j]: 
                    ob_high = df['high'].iloc[j]
                    ob_low = df['low'].iloc[j]
                    return fvg_bot, fvg_top, ob_high, ob_low
    return None, None, None, None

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
    
    symbol_info = mt5.symbol_info(symbol)
    if symbol_info is None: return None
    
    tick_value = symbol_info.trade_tick_value
    tick_size = symbol_info.trade_tick_size
    point = symbol_info.point
    
    loss_per_lot = (sl_distance / point) * tick_value if tick_size > 0 else sl_distance
    if loss_per_lot <= 0: return None
    
    lot_size = max(0.01, min(10.0, round(risk_amount / loss_per_lot, 2)))
    
    print(f"\n💥 BUY SIGNAL: {strategy_reason}")
    if vsa_signal != "NONE":
        print(f"   ↳ Volume Context: {vsa_signal} (Relative Vol: {vsa_rv}x)")
    if is_smt_confirmed:
        print(f"   ↳ SMT Confluence: CONFIRMED (US500 Intermarket)")
        print(f"   ↳ Manipulation Low: {manipulation_low:.2f}" if manipulation_low else "")
    print(f"Confidence: {confidence_score}% | Conviction Cap: {'100%' if is_smt_confirmed else 'Normal'} | Risk: {adjusted_risk:.2f}%")
    print(f"Volume: {lot_size} lots | Entry: {entry_price:.2f}")
    print(f"SL: {final_sl:.2f} ({sl_distance:.2f}pts) | TP: {final_tp:.2f}")
    
    tick = mt5.symbol_info_tick(symbol)
    if (tick.ask - tick.bid) > MAX_SPREAD:
        print(f"❌ Spread too high: {(tick.ask - tick.bid):.2f}")
        return None
        
    request = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": symbol,
        "volume": lot_size,
        "type": mt5.ORDER_TYPE_BUY,
        "price": tick.ask,
        "sl": sl_price,
        "tp": tp_price,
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
        print(f"❌ Order Failed! Code: {getattr(result, 'retcode', 'N/A')}")
        return None
        
    ticket = result.order
    entry_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    print(f"✅ Trade Executed (Ticket: {ticket}). Monitoring...")

    # --- ADD THIS BLOCK FOR DISCORD NOTIFICATION ---
    msg_desc = (
        f"**Symbol:** {symbol}\n"
        f"**Strategy:** {strategy_reason}\n"
        f"**Lots:** {lot_size}\n"
        f"**Entry Price:** {entry_price:.2f}\n"
        f"**SL:** {final_sl:.2f} | **TP:** {final_tp:.2f}\n"
        f"**Confidence:** {confidence_score}%"
    )
    send_discord_notification(f"🟢 BUY Trade Executed! (Ticket: {ticket})", msg_desc, color=0x00FF00) # Green
    # -----------------------------------------------
    
    daily_stats["trade_count"] += 1
    if result and result.retcode == mt5.TRADE_RETCODE_DONE:
        ticket = result.order
        entry_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    monitor_and_log_trade(ticket, entry_time, symbol, lot_size, entry_price, final_sl, final_tp, strategy_reason, vsa_signal, vsa_rv)
    return ticket

def monitor_and_log_trade(ticket, entry_time, symbol, lot_size, entry_price, sl_price, tp_price, strategy_reason, vsa_signal, vsa_rv):
    global daily_stats
    max_wait = 3600
    elapsed = 0
    
    def safe_mt5_call(func, *args, max_retries=3, retry_delay=2, **kwargs):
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
    
    # --- 1. FETCH CURRENT VOLATILITY ---
    _, atr, _ = check_volatility_and_chop_v2(symbol)
    if atr is None or atr == 0:
        atr = 20.0  

    reward_distance = tp_price - entry_price
    activation_points = reward_distance * 0.70
    trail_distance = max(15.0, atr * 1.5)
    step_points = max(2.0, reward_distance * 0.15)
    
    print(f"📊 Dynamic Trail Set -> ATR: {atr:.1f}pts | Reward: {reward_distance:.1f}pts")
    print(f"   ↳ Trail activates at: +{activation_points:.1f}pts | Trail Distance: {trail_distance:.1f}pts")
    
    current_sl = sl_price
    position_confirmed_open = False
    
    # --- VERIFY POSITION EXISTS BEFORE MONITORING ---
    our_pos = None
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
                    our_pos = p
                    position_confirmed_open = True
                    print(f"✅ Position {ticket} confirmed. Starting monitoring...")
                    break
        if position_confirmed_open:
            break
        time.sleep(2)
        elapsed += 2
    
    if not position_confirmed_open:
        print(f"❌ Position {ticket} NOT FOUND after 30s. Verify in MT5 terminal.")
        return
    
    while elapsed < max_wait:
        all_positions, conn_error = safe_mt5_call(mt5.positions_get, symbol=symbol, magic=MAGIC_NUMBER)
        if conn_error:
            print(f"[CONN] Connection error during monitoring, retrying...")
            time.sleep(5)
            elapsed += 5
            continue
        our_pos = None
        
        if all_positions:
            for p in all_positions:
                if p.ticket == ticket:
                    our_pos = p
                    break
        
        if our_pos is None:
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
                            our_pos = p
                            break
                if our_pos:
                    break
                empty_sync_attempts += 1
                print(f"⚠️ MT5 sync {empty_sync_attempts}/3 for ticket {ticket}...")
            
            if our_pos is None and connection_failed:
                print(f"[CONN] Connection lost for extended period. Waiting and retrying...")
                time.sleep(10)
                elapsed += 10
                continue
            elif our_pos is None and not connection_failed:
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
        
        if our_pos:
            current_price = our_pos.price_current
            
            if our_pos.type == mt5.ORDER_TYPE_BUY:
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
                            "tp": our_pos.tp,
                            "magic": MAGIC_NUMBER
                        }
                        result = mt5.order_send(request)
                        if result.retcode == mt5.TRADE_RETCODE_DONE:
                            print(f"🛡️ BREAKEVEN HIT: Price at {current_price:.2f}. SL secured at {be_sl:.2f}")
                            current_sl = be_sl
                
                elif distance_in_favor >= activation_points:
                    proposed_sl = current_price - trail_distance
                    if proposed_sl > (current_sl + step_points):
                        request = {
                            "action": mt5.TRADE_ACTION_SLTP,
                            "position": ticket,
                            "symbol": symbol,
                            "sl": proposed_sl,
                            "tp": our_pos.tp,
                            "magic": MAGIC_NUMBER
                        }
                        result = mt5.order_send(request)
                        if result.retcode == mt5.TRADE_RETCODE_DONE:
                            locked_profit = proposed_sl - entry_price
                            print(f"📈 TRAIL UP: SL moved to {proposed_sl:.2f} (Locked in {locked_profit:.2f} pts)")
                            current_sl = proposed_sl
                        else:
                            print(f"⚠️ Trailing SL update failed. Code: {result.retcode}")
        
        # Poll faster (every 5 seconds) to catch fast Nasdaq spikes
        time.sleep(5)  
        elapsed += 5
        
    # --- TRADE CLOSED LOGIC ---
    deals = None
    connection_failed = False
    for sync_attempt in range(5):
        time.sleep(3)
        deals, conn_error = safe_mt5_call(mt5.history_deals_get, position=ticket)
        if conn_error:
            connection_failed = True
            print(f"[CONN] Connection error during history sync, retry {sync_attempt + 1}/5...")
            continue
        if deals and len(deals) > 1:
            break
        print(f"⚠️ MT5 history sync {sync_attempt + 1}/5 for ticket {ticket}...")
    
    if connection_failed and (deals is None or len(deals) <= 1):
        print(f"[CONN] Connection lost. Trade may still be open. Rechecking positions...")
        all_positions, _ = safe_mt5_call(mt5.positions_get, symbol=symbol, magic=MAGIC_NUMBER)
        our_pos = None
        if all_positions:
            for p in all_positions:
                if p.ticket == ticket:
                    print(f"[CONN] Trade {ticket} still open! Resuming monitoring...")
                    our_pos = p
                    time.sleep(5)
                    elapsed += 5
                    break
        
        if our_pos is not None:
            print(f"[CONN] Resuming monitoring for ticket {ticket}...")
            time.sleep(5)
            elapsed += 5
        else:
            close_price, profit, outcome = 0.0, 0.0, "UNKNOWN"
    else:
        close_price, profit, outcome = 0.0, 0.0, "UNKNOWN"
    
    if deals and len(deals) > 1:
        profit = sum(d.profit for d in deals)
        close_price = deals[-1].price
        
        if profit > 0:
            outcome = "WIN"
        elif profit <= 0 and current_sl > entry_price:
            outcome = "WIN (TRAILED)"
        else:
            outcome = "LOSS"
        
        print(f"\n🔔 Trade {ticket} Closed: {outcome} | P&L: ${profit:.2f}")
    else:
        print(f"\n⚠️ Trade {ticket} NOT confirmed in history after 15s sync. Last SL: {current_sl:.2f}")
        print(f"⚠️ Please verify ticket {ticket} in MT5 terminal.")
        return

    # --- ADD THIS BLOCK FOR DISCORD CLOSURE NOTIFICATION ---
    embed_color = 0x00FF00 if profit > 0 else 0xFF0000 # Green for win, Red for loss
    close_desc = (
        f"**Symbol:** {symbol}\n"
        f"**Outcome:** {outcome}\n"
        f"**P&L:** ${profit:.2f}\n"
        f"**Close Price:** {close_price:.2f}"
    )
    send_discord_notification(f"🔔 Trade Closed (Ticket: {ticket})", close_desc, color=embed_color)
    # -------------------------------------------------------
    
    # Update Daily Stats
    daily_stats["last_trade_profit"] = profit
    if profit < 0 and "TRAILED" not in outcome: 
        daily_stats["consecutive_losses"] += 1
    else: 
        daily_stats["consecutive_losses"] = 0
    
    # Log to CSV
    log_filename = "USTEC_Researched.csv"
    file_exists = os.path.isfile(log_filename)
    with open(log_filename, mode='a', newline='') as file:
        writer = csv.writer(file)
        if not file_exists:
            writer.writerow(["Entry_Time", "Symbol", "Strategy", "VSA_Signal", "VSA_RV", "Lot_Size", "Entry_Price", "SL", "TP", "Close_Price", "Profit", "Outcome"])
        writer.writerow([entry_time, symbol, strategy_reason, vsa_signal, vsa_rv, lot_size, entry_price, sl_price, tp_price, close_price, profit, outcome])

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
    print("\n>>> STRATEGY: Trend FVG + OB")
    start_time = time.time()
    scan_count = 0
    
    while time.time() - start_time < 900:
        fvg_bot, fvg_top, ob_high, ob_low = find_fvg_and_ob(SYMBOL)
        tick = mt5.symbol_info_tick(SYMBOL)
        if fvg_bot is None:
            time.sleep(10)
            continue
            
        scan_count += 1
        if scan_count % 10 == 0:
            vsa_hb = get_vsa_analysis(SYMBOL, mt5.TIMEFRAME_M1)
            smt_hb, _ = check_smt_divergence()
            print(f"[{datetime.now().strftime('%H:%M:%S')}] FVG: {fvg_bot:.2f}-{fvg_top:.2f} | Price: {tick.ask:.2f} | Vol: {vsa_hb['signal']} | SMT: {smt_hb}")
            
        entry_zone_top, entry_zone_bot = fvg_bot + 5.0, ob_low - 5.0
        if entry_zone_bot <= tick.ask <= entry_zone_top:
            conf_boost = 10 if check_sp500_confluence_optional() else 0
            triggered, pattern, conf = check_ltf_trigger_v3_vsa(SYMBOL, entry_zone_bot, entry_zone_top, aggressive=True)
            if triggered:
                account = mt5.account_info()
                sl = ob_low - 8.0
                tp = tick.ask + ((tick.ask - sl) * 2)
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

# --- 6. MASTER CONTROL ---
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
        daily_stats["last_trade_profit"] = 0.0  # <-- ADD THIS LINE to break the loop!
        return False, "COOLDOWN_COMPLETE"
        
    if daily_stats["consecutive_losses"] >= 2:
        print(f"\n⛔ 2+ consecutive losses. Pausing for 30 minutes.")
        time.sleep(1800)
        daily_stats["consecutive_losses"] = 0 
        return False, "EXTENDED_BREAK_COMPLETE"
        
    return False, "READY"

def master_control_aggressive():
    print("=" * 60)
    print("🚀 USTEC BUY-ONLY BOT v2.1 (Trend & Counter-Trend Scalp)")
    print("=" * 60)
    
    if not mt5.initialize():
        print("❌ MT5 initialization failed")
        return
    print("✅ Connected to MT5\n")
    
    while True:
        try:
            reset_daily_stats_if_needed()
            should_pause, pause_reason = check_trading_pause()
            if should_pause:
                time.sleep(300)
                continue
                
            active_positions = mt5.positions_get(symbol=SYMBOL)
            # Only pause if THIS specific bot has a position open
            bot_positions = [p for p in active_positions if p.magic == MAGIC_NUMBER] if active_positions else []
            if bot_positions:
                print(f"[{datetime.now().strftime('%H:%M:%S')}] Position active for this bot ({MAGIC_NUMBER}). Monitoring...")
                time.sleep(30)
                continue
                
            current_time = datetime.now(timezone.utc)
            hour = current_time.hour
            in_window, window_name = is_in_trading_window(hour)
            is_pm = is_premarket(hour)
            
            trend_bias, trend_score = get_trend_bias(SYMBOL)
            vol_safe, atr, atr_trend = check_volatility_and_chop_v2(SYMBOL)
            spread_ok, spread = is_spread_acceptable(SYMBOL, atr)
            
            vsa_context = get_vsa_analysis(SYMBOL, mt5.TIMEFRAME_M5)
            smt_type, _ = check_smt_divergence()
            
            print(f"\n[{current_time.strftime('%H:%M:%S')}] Window: {window_name or 'NONE'} | "
                  f"Bias: {trend_bias} ({trend_score}) | ATR: {atr:.1f} ({atr_trend}) | Spread: {spread:.2f}\n"
                  f"   ↳ VSA: {vsa_context['signal']} (RV: {vsa_context['rv']}) | SMT: {smt_type}")
                  
            if trend_bias == "UNKNOWN":
                print("❌ Need H1 History Data! Please open MT5, view USTEC on H1 chart, and scroll back.")
                time.sleep(60)
                continue
            
            if not vol_safe:
                print("❌ Volatility outside safe range")
                time.sleep(60)
                continue
                
            if not spread_ok:
                print("❌ Spread too high")
                time.sleep(30)
                continue
                
            if not in_window and not is_pm:
                print("⏸️ Outside trading windows")
                time.sleep(120)
                continue
                
            trade_taken = False
            
            # PRIORITY 1: Pre-Market Sweep (if in window)
            if is_pm and trend_bias in ["STRONG_BULL", "WEAK_BULL", "RECOVERY"]:
                trade_taken = run_premarket_sweep_v2()
                
            # PRIORITY 2: Trend Following (if bullish)
            if not trade_taken and trend_bias in ["STRONG_BULL", "WEAK_BULL"]:
                if trend_score >= 80: trade_taken = run_trend_fvg_strategy()
                if not trade_taken: trade_taken = run_breakout_strategy()
                if not trade_taken: trade_taken = run_ema_bounce_strategy()
                
            # PRIORITY 3: Recovery
            if not trade_taken and trend_bias == "RECOVERY":
                trade_taken = run_counter_trend_divergence()
                if not trade_taken: trade_taken = run_ema_bounce_strategy()
                
            # PRIORITY 4: Bear-Market Counter-Trend Scalping
            if not trade_taken and trend_bias == "BEAR":
                # 1. Catch a pre-market sweep trap first (if in NY Open)
                if is_pm or hour in [14, 15]: 
                    trade_taken = run_premarket_sweep_v2() 
                # 2. Extreme RSI Divergence
                if not trade_taken:
                    trade_taken = run_counter_trend_divergence()
                # 3. Violent over-extension (Rubber band snap)
                if not trade_taken:
                    trade_taken = run_deep_oversold_scalp_bear()
                    
            if trade_taken:
                print(f"\n✅ Trade completed. Daily count: {daily_stats['trade_count']}/{MAX_DAILY_TRADES}")
                time.sleep(30)
            else:
                print(f"\n⏸️ No setup found. Rechecking in 20s...")
                time.sleep(20)
                
        except KeyboardInterrupt:
            print("\n\n🛑 Shutdown requested by user")
            break
        except Exception as e:
            print(f"\n❌ Error in main loop: {e}")
            time.sleep(60)
            
    print("\n🔌 Shutting down MT5 connection...")
    mt5.shutdown()

if __name__ == "__main__":
    try:
        master_control_aggressive()
    except Exception as e:
        print(f"\n💥 Fatal error: {e}")
        mt5.shutdown()