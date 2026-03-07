# -*- coding: utf-8 -*-
"""
==========================================================
Webhook Server - รับ Alert จาก TradingView + จำลอง Order
==========================================================
วิธีใช้:
  1. รัน: python webhook_server.py
  2. ใช้ ngrok เปิด tunnel: ngrok http 5000
  3. Copy URL จาก ngrok ไปใส่ใน TradingView Alert -> Webhook URL
  4. ดูผลที่ http://localhost:5000/dashboard

Features:
  - รับ Webhook JSON จาก TradingView Pine Script
  - จำลองการเปิด/ปิด Order (Paper Trading)
  - คำนวณ P&L ทุกไม้ (ทั้ง Win และ Loss)
  - แสดง Dashboard สรุปผล (Win Rate, Total P&L, DD)
  - บันทึก Trade Log ลง CSV
==========================================================
"""
import sys
if sys.platform == 'win32':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')

from flask import Flask, request, jsonify, render_template_string
import json
import csv
import os
from datetime import datetime

app = Flask(__name__)

# ===== Config =====
INITIAL_CAPITAL = 280.0    # ~10,000 THB in USD
LEVERAGE = 5
COMMISSION_PCT = 0.04
RISK_PCT = 3.0              # Risk 3% per trade
THB_RATE = 35.7             # THB/USD exchange rate
LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'trade_log.csv')

# ===== State =====
state = {
    'capital': INITIAL_CAPITAL,
    'position': None,
    'entry_price': 0,
    'entry_time': None,
    'sl': 0,
    'tp': 0,
    'trades': [],
    'open_trade': None,
    'peak_capital': INITIAL_CAPITAL,
    'max_dd_pct': 0,
    'latest_signal': None,    # Latest signal with OKX values
}


def init_csv():
    """สร้างไฟล์ CSV ถ้ายังไม่มี"""
    if not os.path.exists(LOG_FILE):
        with open(LOG_FILE, 'w', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            writer.writerow([
                'Trade#', 'Type', 'EntryTime', 'EntryPrice', 'ExitTime', 'ExitPrice',
                'SL', 'TP', 'PnL_USD', 'PnL_Pct', 'Result', 'Capital_After', 'Reason'
            ])


def calculate_pnl(direction, entry_price, exit_price, capital):
    """คำนวณ P&L สำหรับ Futures position"""
    if direction == 'LONG':
        pnl_pct = ((exit_price - entry_price) / entry_price) * 100 * LEVERAGE
    else:  # SHORT
        pnl_pct = ((entry_price - exit_price) / entry_price) * 100 * LEVERAGE
    
    # Commission (round trip)
    pnl_pct -= COMMISSION_PCT * 2
    
    pnl_usd = capital * (pnl_pct / 100)
    return pnl_pct, pnl_usd


def close_position(exit_price, reason="signal"):
    """ปิด Position และบันทึกผล"""
    if state['position'] is None:
        return None
    
    pnl_pct, pnl_usd = calculate_pnl(
        state['position'], state['entry_price'], exit_price, state['capital']
    )
    
    new_capital = state['capital'] + pnl_usd
    result = 'WIN' if pnl_usd > 0 else 'LOSS'
    
    trade = {
        'number': len(state['trades']) + 1,
        'type': state['position'],
        'entry_time': state['entry_time'],
        'entry_price': state['entry_price'],
        'exit_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'exit_price': exit_price,
        'sl': state['sl'],
        'tp': state['tp'],
        'pnl_usd': round(pnl_usd, 2),
        'pnl_pct': round(pnl_pct, 2),
        'result': result,
        'capital_after': round(new_capital, 2),
        'reason': reason,
    }
    
    state['trades'].append(trade)
    state['capital'] = new_capital
    state['position'] = None
    state['open_trade'] = None
    
    # Update peak & drawdown
    if new_capital > state['peak_capital']:
        state['peak_capital'] = new_capital
    dd = ((new_capital - state['peak_capital']) / state['peak_capital']) * 100
    if dd < state['max_dd_pct']:
        state['max_dd_pct'] = dd
    
    # Log to CSV
    with open(LOG_FILE, 'a', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow([
            trade['number'], trade['type'], trade['entry_time'], trade['entry_price'],
            trade['exit_time'], trade['exit_price'], trade['sl'], trade['tp'],
            trade['pnl_usd'], trade['pnl_pct'], trade['result'], trade['capital_after'],
            trade['reason']
        ])
    
    return trade


def open_position(direction, price, sl, tp):
    """เปิด Position ใหม่"""
    # ถ้ามี position อยู่ ปิดก่อน
    if state['position'] is not None:
        close_position(price, reason="reversed")
    
    state['position'] = direction
    state['entry_price'] = price
    state['entry_time'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    state['sl'] = sl
    state['tp'] = tp
    state['open_trade'] = {
        'type': direction,
        'entry_price': price,
        'entry_time': state['entry_time'],
        'sl': sl,
        'tp': tp,
    }


# ===== Routes =====

@app.route('/webhook', methods=['POST'])
def webhook():
    """รับ Webhook จาก TradingView + คำนวณค่าสำหรับ OKX"""
    try:
        data = request.json or json.loads(request.data.decode('utf-8'))
    except:
        return jsonify({'error': 'Invalid JSON'}), 400
    
    action = data.get('action', '').upper()
    price = float(data.get('price', 0))
    sl = float(data.get('sl', 0))
    tp = float(data.get('tp', 0))
    atr_val = float(data.get('atr', 0))
    qty_from_tv = float(data.get('qty', 0))
    symbol = data.get('symbol', 'BTCUSDT')
    
    timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    print(f"\n[{timestamp}] Webhook: {action} @ {price}")
    
    result = None
    
    # คำนวณค่าสำหรับ OKX
    if action in ('LONG', 'SHORT'):
        risk_usd = state['capital'] * (RISK_PCT / 100)
        risk_thb = risk_usd * THB_RATE
        sl_dist = abs(price - sl)
        tp_dist = abs(tp - price)
        qty = risk_usd / sl_dist if sl_dist > 0 else 0
        margin_usd = (qty * price) / LEVERAGE
        margin_thb = margin_usd * THB_RATE
        reward_usd = qty * tp_dist
        reward_thb = reward_usd * THB_RATE
        rr_ratio = tp_dist / sl_dist if sl_dist > 0 else 0
        
        state['latest_signal'] = {
            'action': action,
            'symbol': symbol,
            'time': timestamp,
            'price': price,
            'sl': sl,
            'tp': tp,
            'atr': atr_val,
            'qty_btc': round(qty, 6),
            'risk_usd': round(risk_usd, 2),
            'risk_thb': round(risk_thb, 2),
            'reward_usd': round(reward_usd, 2),
            'reward_thb': round(reward_thb, 2),
            'rr_ratio': round(rr_ratio, 1),
            'margin_usd': round(margin_usd, 2),
            'margin_thb': round(margin_thb, 2),
            'leverage': LEVERAGE,
        }
        
        print(f"  ===== OKX VALUES =====")
        print(f"  Direction: {action}")
        print(f"  Amount:    {qty:.6f} BTC")
        print(f"  TP Price:  {tp:,.1f} USDT")
        print(f"  SL Price:  {sl:,.1f} USDT")
        print(f"  Risk:      {risk_thb:,.0f} THB (${risk_usd:.2f})")
        print(f"  Reward:    {reward_thb:,.0f} THB (${reward_usd:.2f})")
        print(f"  R:R Ratio: 1:{rr_ratio:.1f}")
        print(f"  ========================")
    
    if action == 'LONG':
        open_position('LONG', price, sl, tp)
        msg = f"LONG @ {price} | SL: {sl} | TP: {tp}"
        
    elif action == 'SHORT':
        open_position('SHORT', price, sl, tp)
        msg = f"SHORT @ {price} | SL: {sl} | TP: {tp}"
        
    elif action in ('CLOSE_LONG', 'CLOSE_SHORT'):
        result = close_position(price, reason="signal_close")
        direction = 'LONG' if action == 'CLOSE_LONG' else 'SHORT'
        msg = f"Closed {direction} @ {price}"
        if result:
            msg += f" | PnL: ${result['pnl_usd']:+.2f} ({result['pnl_pct']:+.2f}%) [{result['result']}]"
        state['latest_signal'] = {
            'action': action,
            'symbol': symbol,
            'time': timestamp,
            'price': price,
            'pnl': result['pnl_usd'] if result else 0,
        }
    else:
        msg = f"Unknown action: {action}"
    
    print(f"  -> {msg}")
    print(f"  -> Capital: ${state['capital']:.2f}")
    
    return jsonify({
        'status': 'ok',
        'message': msg,
        'capital': state['capital'],
        'position': state['position'],
        'trade': result,
        'okx_values': state['latest_signal'],
    })


@app.route('/simulate', methods=['POST'])
def simulate():
    """จำลองการเปิด/ปิด order ด้วยมือ"""
    data = request.json or {}
    action = data.get('action', '').upper()
    price = float(data.get('price', 0))
    sl = float(data.get('sl', 0))
    tp = float(data.get('tp', 0))
    
    if action in ('LONG', 'SHORT'):
        open_position(action, price, sl, tp)
        return jsonify({'status': 'ok', 'message': f'Opened {action} @ {price}'})
    elif action in ('CLOSE', 'CLOSE_LONG', 'CLOSE_SHORT'):
        result = close_position(price, reason="manual")
        return jsonify({'status': 'ok', 'trade': result, 'capital': state['capital']})
    
    return jsonify({'error': 'Use action: LONG, SHORT, CLOSE'}), 400


@app.route('/check_sltp', methods=['POST'])
def check_sltp():
    """Check ว่า SL/TP โดน hit มั้ย (เรียกด้วย current price)"""
    data = request.json or {}
    price = float(data.get('price', 0))
    
    if state['position'] is None:
        return jsonify({'status': 'no_position'})
    
    if state['position'] == 'LONG':
        if price <= state['sl']:
            result = close_position(state['sl'], reason="SL_HIT")
            return jsonify({'status': 'sl_hit', 'trade': result, 'capital': state['capital']})
        elif price >= state['tp']:
            result = close_position(state['tp'], reason="TP_HIT")
            return jsonify({'status': 'tp_hit', 'trade': result, 'capital': state['capital']})
    elif state['position'] == 'SHORT':
        if price >= state['sl']:
            result = close_position(state['sl'], reason="SL_HIT")
            return jsonify({'status': 'sl_hit', 'trade': result, 'capital': state['capital']})
        elif price <= state['tp']:
            result = close_position(state['tp'], reason="TP_HIT")
            return jsonify({'status': 'tp_hit', 'trade': result, 'capital': state['capital']})
    
    # Calc unrealized PnL
    pnl_pct, pnl_usd = calculate_pnl(state['position'], state['entry_price'], price, state['capital'])
    return jsonify({
        'status': 'open',
        'position': state['position'],
        'entry_price': state['entry_price'],
        'current_price': price,
        'unrealized_pnl_usd': round(pnl_usd, 2),
        'unrealized_pnl_pct': round(pnl_pct, 2),
    })


@app.route('/status')
def status():
    """API: สถานะปัจจุบัน"""
    trades = state['trades']
    wins = sum(1 for t in trades if t['result'] == 'WIN')
    losses = sum(1 for t in trades if t['result'] == 'LOSS')
    wr = (wins / len(trades) * 100) if trades else 0
    total_pnl = sum(t['pnl_usd'] for t in trades)
    
    return jsonify({
        'capital': state['capital'],
        'initial_capital': INITIAL_CAPITAL,
        'total_pnl': round(total_pnl, 2),
        'return_pct': round((state['capital'] / INITIAL_CAPITAL - 1) * 100, 2),
        'position': state['position'],
        'open_trade': state['open_trade'],
        'total_trades': len(trades),
        'wins': wins,
        'losses': losses,
        'win_rate': round(wr, 1),
        'max_drawdown_pct': round(state['max_dd_pct'], 2),
        'trades': trades[-10:],  # Last 10 trades
    })


@app.route('/dashboard')
@app.route('/')
def dashboard():
    """Dashboard แสดงผลสรุป + OKX Signal Values"""
    trades = state['trades']
    wins = sum(1 for t in trades if t['result'] == 'WIN')
    losses = sum(1 for t in trades if t['result'] == 'LOSS')
    wr = (wins / len(trades) * 100) if trades else 0
    total_pnl = sum(t['pnl_usd'] for t in trades)
    ret_pct = (state['capital'] / INITIAL_CAPITAL - 1) * 100
    
    # Build trades HTML
    trades_html = ""
    for t in reversed(trades[-20:]):
        color = '#0ecb81' if t['result'] == 'WIN' else '#f6465d'
        trades_html += f"""
        <tr style="border-bottom:1px solid #2a2e36;">
            <td style="padding:8px;">#{t['number']}</td>
            <td style="padding:8px;">{t['type']}</td>
            <td style="padding:8px;font-size:11px;">{t['entry_time']}</td>
            <td style="padding:8px;">${t['entry_price']:,.2f}</td>
            <td style="padding:8px;font-size:11px;">{t['exit_time']}</td>
            <td style="padding:8px;">${t['exit_price']:,.2f}</td>
            <td style="padding:8px;color:{color};font-weight:bold;">${t['pnl_usd']:+.2f}</td>
            <td style="padding:8px;color:{color};font-weight:bold;">{t['pnl_pct']:+.2f}%</td>
            <td style="padding:8px;color:{color};font-weight:bold;">{t['result']}</td>
            <td style="padding:8px;">${t['capital_after']:,.2f}</td>
        </tr>"""
    
    # Signal alert box
    sig = state.get('latest_signal')
    if sig and sig.get('action') in ('LONG', 'SHORT'):
        sig_color = '#0ecb81' if sig['action'] == 'LONG' else '#f6465d'
        sig_bg = 'rgba(14,203,129,0.1)' if sig['action'] == 'LONG' else 'rgba(246,70,93,0.1)'
        sig_icon = '🟢' if sig['action'] == 'LONG' else '🔴'
        btn_text = f"Open {sig['action'].lower()} {sig['leverage']}x"
        signal_html = f"""
    <div class="signal-box" style="background:{sig_bg};border:2px solid {sig_color};border-radius:12px;padding:20px;margin-bottom:20px;">
        <h2 style="color:{sig_color};margin-bottom:15px;text-align:center;font-size:22px;">
            {sig_icon} สัญญาณ {sig['action']} | ใส่ค่านี้ลง OKX
        </h2>
        <p style="text-align:center;color:#848e9c;font-size:12px;margin-bottom:15px;">เวลา: {sig['time']}</p>
        
        <div style="background:#12151a;border-radius:10px;padding:16px;text-align:center;margin-bottom:16px;">
            <div style="color:#848e9c;font-size:12px;">AMOUNT (จำนวน BTC)</div>
            <div style="font-size:32px;font-weight:800;color:#fcd535;">{sig['qty_btc']}</div>
            <div style="color:#848e9c;font-size:12px;">BTC</div>
        </div>
        
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:16px;">
            <div style="background:#12151a;border-radius:8px;padding:12px;text-align:center;">
                <div style="color:#848e9c;font-size:11px;">TP Price</div>
                <div style="color:#0ecb81;font-size:18px;font-weight:700;">{sig['tp']:,.1f}</div>
            </div>
            <div style="background:#12151a;border-radius:8px;padding:12px;text-align:center;">
                <div style="color:#848e9c;font-size:11px;">SL Price</div>
                <div style="color:#f6465d;font-size:18px;font-weight:700;">{sig['sl']:,.1f}</div>
            </div>
        </div>
        
        <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:10px;margin-bottom:16px;">
            <div style="background:#12151a;border-radius:8px;padding:10px;text-align:center;">
                <div style="color:#848e9c;font-size:10px;">เสี่ยง</div>
                <div style="color:#f6465d;font-weight:700;">{sig['risk_thb']:,.0f} ฿</div>
            </div>
            <div style="background:#12151a;border-radius:8px;padding:10px;text-align:center;">
                <div style="color:#848e9c;font-size:10px;">เป้ากำไร</div>
                <div style="color:#0ecb81;font-weight:700;">{sig['reward_thb']:,.0f} ฿</div>
            </div>
            <div style="background:#12151a;border-radius:8px;padding:10px;text-align:center;">
                <div style="color:#848e9c;font-size:10px;">R:R Ratio</div>
                <div style="color:#1e90ff;font-weight:700;">1:{sig['rr_ratio']}</div>
            </div>
        </div>
        
        <div style="background:linear-gradient(135deg,rgba(30,144,255,0.1),rgba(14,203,129,0.08));border:1px solid rgba(30,144,255,0.3);border-radius:10px;padding:14px;">
            <div style="color:#848e9c;font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:1px;margin-bottom:10px;">📱 Steps ใน OKX</div>
            <div style="font-size:13px;line-height:2;">
                <span style="background:#1e90ff;color:#fff;border-radius:50%;padding:2px 7px;font-size:11px;font-weight:700;">1</span> ตั้ง <b style="color:#fcd535;">Cross {sig['leverage']}x</b><br>
                <span style="background:#1e90ff;color:#fff;border-radius:50%;padding:2px 7px;font-size:11px;font-weight:700;">2</span> เลือก <b style="color:#fcd535;">Market Order</b><br>
                <span style="background:#1e90ff;color:#fff;border-radius:50%;padding:2px 7px;font-size:11px;font-weight:700;">3</span> Amount = <b style="color:#fcd535;">{sig['qty_btc']} BTC</b><br>
                <span style="background:#1e90ff;color:#fff;border-radius:50%;padding:2px 7px;font-size:11px;font-weight:700;">4</span> ✅ เปิด TP/SL<br>
                <span style="background:#1e90ff;color:#fff;border-radius:50%;padding:2px 7px;font-size:11px;font-weight:700;">5</span> TP = <b style="color:#0ecb81;">{sig['tp']:,.1f} USDT</b><br>
                <span style="background:#1e90ff;color:#fff;border-radius:50%;padding:2px 7px;font-size:11px;font-weight:700;">6</span> SL = <b style="color:#f6465d;">{sig['sl']:,.1f} USDT</b><br>
                <span style="background:#1e90ff;color:#fff;border-radius:50%;padding:2px 7px;font-size:11px;font-weight:700;">7</span> กดปุ่ม <b style="color:{sig_color};">{btn_text}</b>
            </div>
        </div>
    </div>"""
    elif sig and sig.get('action') in ('CLOSE_LONG', 'CLOSE_SHORT'):
        pnl = sig.get('pnl', 0)
        pnl_color = '#0ecb81' if pnl >= 0 else '#f6465d'
        signal_html = f"""
    <div class="signal-box" style="background:#12151a;border:1px solid #2a2e36;border-radius:12px;padding:20px;margin-bottom:20px;text-align:center;">
        <h2 style="color:#fcd535;margin-bottom:8px;">⚡ ปิดออเดอร์แล้ว</h2>
        <p style="color:#848e9c;font-size:12px;">{sig['time']}</p>
        <p style="font-size:20px;font-weight:700;color:{pnl_color};margin-top:8px;">PnL: ${pnl:+.2f}</p>
    </div>"""
    else:
        signal_html = """
    <div style="background:#12151a;border:1px dashed #2a2e36;border-radius:12px;padding:30px;margin-bottom:20px;text-align:center;">
        <p style="color:#848e9c;font-size:16px;">⏳ รอสัญญาณจาก TradingView...</p>
        <p style="color:#555;font-size:12px;margin-top:8px;">เมื่อมีสัญญาณ LONG/SHORT จะแสดงค่าที่ต้องใส่ใน OKX ตรงนี้</p>
    </div>"""
    
    # Position info
    pos_html = '<span style="color:#555;">ไม่มี Position</span>'
    if state['position']:
        color = '#0ecb81' if state['position'] == 'LONG' else '#f6465d'
        pos_html = f"""
        <span style="color:{color};font-weight:bold;font-size:20px;">{state['position']}</span>
        @ ${state['entry_price']:,.2f}<br>
        <small style="color:#848e9c;">SL: ${state['sl']:,.2f} | TP: ${state['tp']:,.2f}</small>
        """
    
    html = f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta http-equiv="refresh" content="10">
    <title>⚡ Trading Signal Dashboard</title>
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700;800&display=swap" rel="stylesheet">
    <style>
        * {{ margin:0; padding:0; box-sizing:border-box; }}
        body {{ font-family:'Inter',sans-serif; background:#0b0e11; color:#eaecef; padding:16px; }}
        .header {{ text-align:center; padding:16px; background:linear-gradient(135deg,#1a1d24,#12151a); border:1px solid #2a2e36; border-radius:12px; margin-bottom:16px; }}
        .header h1 {{ background:linear-gradient(135deg,#0ecb81,#1e90ff); -webkit-background-clip:text; -webkit-text-fill-color:transparent; font-size:20px; }}
        .cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(140px,1fr)); gap:10px; margin-bottom:16px; }}
        .card {{ background:#1a1d24; border:1px solid #2a2e36; border-radius:10px; padding:14px; text-align:center; }}
        .card .label {{ color:#848e9c; font-size:10px; text-transform:uppercase; letter-spacing:0.5px; margin-bottom:4px; }}
        .card .value {{ font-size:20px; font-weight:700; }}
        .green {{ color:#0ecb81; }} .red {{ color:#f6465d; }} .blue {{ color:#1e90ff; }} .yellow {{ color:#fcd535; }}
        .section {{ background:#1a1d24; border:1px solid #2a2e36; border-radius:10px; padding:16px; margin-bottom:16px; }}
        .section h2 {{ color:#1e90ff; font-size:14px; margin-bottom:10px; }}
        table {{ width:100%; border-collapse:collapse; font-size:12px; }}
        th {{ background:#12151a; padding:8px; text-align:left; color:#848e9c; font-size:11px; }}
        td {{ padding:8px; }}
    </style>
</head>
<body>
    <div class="header">
        <h1>⚡ 4H Trend Follower — Signal Dashboard</h1>
        <p style="color:#848e9c;font-size:11px;margin-top:4px;">BTC/USDT Futures | {LEVERAGE}x | Auto-refresh 10s</p>
    </div>
    
    {signal_html}
    
    <div class="cards">
        <div class="card">
            <div class="label">Capital</div>
            <div class="value {'green' if state['capital'] >= INITIAL_CAPITAL else 'red'}">${state['capital']:,.2f}</div>
        </div>
        <div class="card">
            <div class="label">Return</div>
            <div class="value {'green' if ret_pct >= 0 else 'red'}">{ret_pct:+.1f}%</div>
        </div>
        <div class="card">
            <div class="label">Win Rate</div>
            <div class="value {'green' if wr > 50 else 'red'}">{wr:.0f}%</div>
        </div>
        <div class="card">
            <div class="label">W / L</div>
            <div class="value blue">{wins}/{losses}</div>
        </div>
        <div class="card">
            <div class="label">Max DD</div>
            <div class="value red">{state['max_dd_pct']:.1f}%</div>
        </div>
        <div class="card">
            <div class="label">Position</div>
            <div class="value">{pos_html}</div>
        </div>
    </div>
    
    <div class="section">
        <h2>📜 Trade History</h2>
        {'<p style="color:#555;font-size:13px;">ยังไม่มีการเทรด รอสัญญาณ...</p>' if not trades else ''}
        <table>
            <tr><th>#</th><th>Type</th><th>Entry</th><th>Entry $</th><th>Exit</th><th>Exit $</th><th>PnL $</th><th>PnL %</th><th>Result</th><th>Capital</th></tr>
            {trades_html}
        </table>
    </div>
    
    <div style="background:#1a1d24;border:1px solid #2a2e36;border-radius:10px;padding:16px;margin-bottom:16px;">
        <div style="color:#848e9c;font-size:10px;text-transform:uppercase;letter-spacing:1px;margin-bottom:10px;font-weight:700;">🧪 Test Signal</div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
            <button onclick="testSignal('LONG')" style="flex:1;min-width:100px;padding:10px;background:rgba(14,203,129,0.15);border:1px solid #0ecb81;color:#0ecb81;border-radius:8px;font-weight:700;cursor:pointer;font-family:inherit;">🟢 Test LONG</button>
            <button onclick="testSignal('SHORT')" style="flex:1;min-width:100px;padding:10px;background:rgba(246,70,93,0.15);border:1px solid #f6465d;color:#f6465d;border-radius:8px;font-weight:700;cursor:pointer;font-family:inherit;">🔴 Test SHORT</button>
            <button onclick="testSignal('CLOSE_LONG')" style="flex:1;min-width:100px;padding:10px;background:rgba(252,213,53,0.1);border:1px solid #fcd535;color:#fcd535;border-radius:8px;font-weight:700;cursor:pointer;font-family:inherit;">⚡ Close</button>
            <button onclick="resetAll()" style="flex:1;min-width:100px;padding:10px;background:rgba(255,255,255,0.05);border:1px solid #555;color:#848e9c;border-radius:8px;font-weight:700;cursor:pointer;font-family:inherit;">🔄 Reset</button>
        </div>
        <p id="testMsg" style="color:#555;font-size:11px;margin-top:8px;text-align:center;"></p>
    </div>
    
    <div style="text-align:center;color:#555;font-size:10px;padding:10px;">
        Webhook: POST /webhook | Test: POST /simulate | Status: GET /status
    </div>
    
    <script>
    function testSignal(action) {{
        let body = {{}};
        if (action === 'LONG') {{
            body = {{"action":"LONG","symbol":"BTCUSDT","price":67816,"sl":64816,"tp":76816,"atr":1500,"qty":0.0028}};
        }} else if (action === 'SHORT') {{
            body = {{"action":"SHORT","symbol":"BTCUSDT","price":67816,"sl":70816,"tp":58816,"atr":1500,"qty":0.0028}};
        }} else {{
            body = {{"action":action,"symbol":"BTCUSDT","price":67816}};
        }}
        
        document.getElementById('testMsg').textContent = '⏳ Sending ' + action + '...';
        fetch('/webhook', {{
            method: 'POST',
            headers: {{'Content-Type': 'application/json'}},
            body: JSON.stringify(body)
        }})
        .then(r => r.json())
        .then(d => {{
            document.getElementById('testMsg').textContent = '✅ ' + d.message;
            setTimeout(() => location.reload(), 1000);
        }})
        .catch(e => {{
            document.getElementById('testMsg').textContent = '❌ Error: ' + e;
        }});
    }}
    
    function resetAll() {{
        fetch('/reset', {{ method: 'POST' }})
        .then(r => r.json())
        .then(d => {{
            document.getElementById('testMsg').textContent = '🔄 ' + d.message;
            setTimeout(() => location.reload(), 500);
        }});
    }}
    </script>
</body>
</html>"""
    return html


@app.route('/reset', methods=['POST'])
def reset():
    """Reset ทุกอย่าง"""
    state['capital'] = INITIAL_CAPITAL
    state['position'] = None
    state['entry_price'] = 0
    state['entry_time'] = None
    state['sl'] = 0
    state['tp'] = 0
    state['trades'] = []
    state['open_trade'] = None
    state['peak_capital'] = INITIAL_CAPITAL
    state['max_dd_pct'] = 0
    
    # Reset CSV
    init_csv()
    return jsonify({'status': 'ok', 'message': 'Reset complete', 'capital': INITIAL_CAPITAL})


if __name__ == '__main__':
    init_csv()
    print("=" * 60)
    print("  EMA+RSI Hybrid - Webhook Trading Server")
    print("=" * 60)
    print(f"  Capital: ${INITIAL_CAPITAL}")
    print(f"  Leverage: {LEVERAGE}x")
    print(f"  Commission: {COMMISSION_PCT}%")
    print(f"  Trade Log: {LOG_FILE}")
    print()
    print("  Endpoints:")
    print("    Dashboard:  http://localhost:5000/")
    print("    Webhook:    http://localhost:5000/webhook")
    print("    Simulate:   http://localhost:5000/simulate")
    print("    Status:     http://localhost:5000/status")
    print()
    print("  For TradingView, use ngrok:")
    print("    ngrok http 5000")
    print("=" * 60)
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=False)
