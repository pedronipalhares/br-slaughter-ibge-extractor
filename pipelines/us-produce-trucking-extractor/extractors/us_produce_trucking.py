"""USDA produce refrigerated truck quotations and equipment availability."""
from import_utils import _ensure_utils_import
import pandas as pd
from produce_sources.ams import collect, field
from produce_sources.common import numeric, publish

def parse(records):
    output=[]
    for r in records:
        low,high=numeric(field(r,'low_price')),numeric(field(r,'high_price'))
        if low is None and high is None:
            continue
        output.append({'DATE':field(r,'report_date'),'COMMODITY':field(r,'commodity'),
                       'DISTRICT':field(r,'district'),'DESTINATION':field(r,'destination_city'),
                       'LOW_USD':low,'HIGH_USD':high,'AVAILABILITY':field(r,'truck_availability'),
                       'PRICE_CHANGE_PCT':numeric(field(r,'price_change (%)')),
                       'PUBLISHED_DATE':field(r,'published_date'),'UNIT':'USD_PER_REPORTED_TRUCKLOAD',
                       'SOURCE':'USDA AMS FVWTRK'})
    return pd.DataFrame(output)

def run():
    return publish(parse(collect(['2375'],'US_PRODUCE_TRUCK_RATES_WEEKLY')),
                   'US_PRODUCE_TRUCK_RATES_WEEKLY',keys=['DATE','COMMODITY','DISTRICT','DESTINATION'],
                   numeric=['LOW_USD','HIGH_USD','PRICE_CHANGE_PCT'],source='USDA AMS FVWTRK',
                   note='Reported refrigerated truckload quotations; rates are route-specific and exclude unreported contract adjustments.')

if __name__ == '__main__':
    run()
