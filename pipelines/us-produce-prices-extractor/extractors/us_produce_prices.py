"""FOB and terminal quotations, with every reported specification retained."""
from import_utils import _ensure_utils_import
from produce_sources.ams import collect, prices, PRICE_KEYS, PRICE_METRICS
from produce_sources.common import publish

def run():
    shipping = prices(collect(['2390', '2395', '2391', '2396'], 'US_PRODUCE_SHIPPING_POINT_DAILY'))
    terminal = prices(collect(['2277', '2314', '2306', '2278', '2315', '2307'], 'US_PRODUCE_TERMINAL_DAILY'))
    if shipping.empty or terminal.empty:
        raise RuntimeError('AMS produce prices incomplete; preserving published history')
    note = 'Spot quotations, USD per reported package unless explicitly per lb; select matching origin, size, grade and package. Midpoint is not a transaction-weighted price.'
    return (publish(shipping, 'US_PRODUCE_SHIPPING_POINT_DAILY', keys=PRICE_KEYS, numeric=PRICE_METRICS, source='USDA AMS', note=note),
            publish(terminal, 'US_PRODUCE_TERMINAL_DAILY', keys=PRICE_KEYS, numeric=PRICE_METRICS, source='USDA AMS', note=note))

if __name__ == '__main__':
    run()
