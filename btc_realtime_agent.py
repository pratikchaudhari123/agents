import time
import requests
from collections import deque

# Configuration
API_URL = 'https://api.coingecko.com/api/v3/simple/price?ids=bitcoin&vs_currencies=usd'
FETCH_INTERVAL_SECONDS = 10
MOVING_AVERAGE_WINDOW = 6  # 1 minute moving avg assuming 10s interval

# Store last N prices
prices = deque(maxlen=MOVING_AVERAGE_WINDOW)


def fetch_btc_price():
    try:
        response = requests.get(API_URL)
        response.raise_for_status()
        data = response.json()
        price = data['bitcoin']['usd']
        return price
    except Exception as e:
        print(f"Error fetching price: {e}")
        return None


def moving_average(data):
    if not data:
        return None
    return sum(data) / len(data)


def run():
    print("Starting BTC real-time analysis agent...")
    while True:
        price = fetch_btc_price()
        if price is not None:
            prices.append(price)
            ma = moving_average(prices)
            print(f"Current BTC price: ${price:.2f}, Moving Average (${MOVING_AVERAGE_WINDOW*FETCH_INTERVAL_SECONDS}s): ${ma:.2f}")
        else:
            print("Skipping this interval due to fetch error.")
        time.sleep(FETCH_INTERVAL_SECONDS)


if __name__ == '__main__':
    run()
