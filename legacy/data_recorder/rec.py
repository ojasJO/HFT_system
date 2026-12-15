import asyncio
import csv
import time
from pathlib import Path
from tempfile import TemporaryDirectory
import uuid
from binance import AsyncClient, BinanceSocketManager

SYMBOLS = ['btcusdt', 'ethusdt', 'solusdt', 'bnbusdt', 'xrpusdt', 'adausdt','drepbusd', 'oaxusdt', 'pntusdt', 'vthousdt']
RECORD_DURATION_MINUTES = 10
DATA_DIR = Path(__file__).resolve().parents[2] / 'data'  # repo-level data/, read by hftsim.feed

async def main():
    print("--- HFT Data Recorder (Optimized) ---")
    print(f"Recording {', '.join(SYMBOLS)} for {RECORD_DURATION_MINUTES} minutes.")
    
    DATA_DIR.mkdir(exist_ok=True)
    client = await AsyncClient.create()
    try:
        with TemporaryDirectory(dir=DATA_DIR) as staging:
            stage = Path(staging)
            await record_stream(client, stage)
            name = "capture-" + uuid.uuid4().hex
            (stage / "market").rename(DATA_DIR / name)
            pointer = stage / "active-recording"
            pointer.write_text(name, encoding="utf-8")
            pointer.replace(DATA_DIR / "active-recording")
            print(f"Recording saved to {DATA_DIR / name}")
    finally:
        await client.close_connection()


async def record_stream(client, stage):
    market = stage / "market"
    market.mkdir()
    with (market / "trades.csv").open("w", newline="") as tf, (market / "quotes.csv").open("w", newline="") as qf:
        trade_writer = csv.writer(tf)
        quote_writer = csv.writer(qf)
        
        trade_writer.writerow(['timestamp', 'symbol', 'price', 'size'])
        quote_writer.writerow(['timestamp', 'symbol', 'bid_price', 'bid_size', 'ask_price', 'ask_size'])
        
        trades = quotes = 0
        bsm = BinanceSocketManager(client)
        
        trade_streams = [f'{s}@trade' for s in SYMBOLS]
        depth_streams = [f'{s}@depth5@100ms' for s in SYMBOLS]
        multiplex_socket = bsm.multiplex_socket(trade_streams + depth_streams)
        
        start_time = time.monotonic()
        
        async with multiplex_socket as socket:
            while time.monotonic() - start_time < RECORD_DURATION_MINUTES * 60:
                try:
                    msg = await asyncio.wait_for(socket.recv(), timeout=5.0)
                    
                    ts = time.time()
                    if msg and (msg.get("e") == "error" or msg.get("data", {}).get("e") == "error"):
                        raise RuntimeError(f"Recording stream failed: {msg}")
                    if msg and 'stream' in msg:
                        if 'trade' in msg['stream']:
                            trade_data = msg['data']
                            row = [ts, trade_data['s'], float(trade_data['p']), float(trade_data['q'])]
                            trade_writer.writerow(row)
                            trades += 1

                        elif 'depth' in msg['stream']:
                            depth_data = msg['data']
                            best_bid = depth_data['bids'][0]
                            best_ask = depth_data['asks'][0]
                            symbol = msg['stream'].split('@')[0].upper()
                            row = [ts, symbol, float(best_bid[0]), float(best_bid[1]), float(best_ask[0]), float(best_ask[1])]
                            quote_writer.writerow(row)
                            quotes += 1

                except asyncio.TimeoutError:
                    pass
        if not trades or not quotes:
            raise ValueError("Recording requires both trades and quotes")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nRecording stopped by user.")