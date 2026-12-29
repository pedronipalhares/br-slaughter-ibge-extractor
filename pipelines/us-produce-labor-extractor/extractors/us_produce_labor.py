"""BLS food-manufacturing and total-private wage cost proxies, USD/hour."""
import os
import pandas as pd
from dotenv import load_dotenv
from import_utils import _ensure_utils_import
from produce_sources.common import ROOT,post_json,publish
URL='https://api.bls.gov/publicAPI/v2/timeseries/data/'
SERIES={'CES3231100003':'Food manufacturing','CES0500000003':'Total private'}


def fetch():
    load_dotenv(ROOT/'.env')
    body={'seriesid':list(SERIES),'startyear':'2020','endyear':str(pd.Timestamp.today().year),'catalog':True}
    if os.getenv('BLS_API_KEY'):body['registrationkey']=os.environ['BLS_API_KEY']
    payload=post_json(URL,body);output=[]
    for series in payload.get('Results',{}).get('series',[]):
        sid=series['seriesID'];label=SERIES[sid]
        # Official catalog verifies the identity instead of trusting numeric IDs.
        title=series.get('catalog',{}).get('series_title','')
        if title and label.lower() not in title.lower():raise RuntimeError('BLS wage series identity changed')
        for r in series.get('data',[]):
            if r['period'].startswith('M') and 1<=int(r['period'][1:])<=12:
                output.append({'DATE':f"{r['year']}-{int(r['period'][1:]):02d}-01",'INDICATOR':sid,
                    'INDUSTRY':label,'VALUE':r['value'],'UNIT':'USD_PER_HOUR','SEASONALLY_ADJUSTED':'yes',
                    'PRELIMINARY':any(f.get('code')=='P' for f in r.get('footnotes',[])),'SOURCE':'BLS CES '+title})
    d=pd.DataFrame(output)
    if d.empty or set(SERIES)-set(d.INDICATOR):raise RuntimeError('BLS wage query incomplete')
    return d


def run():
    return publish(fetch(),'US_PRODUCE_LABOR_MONTHLY',keys=['DATE','INDICATOR'],numeric=['VALUE'],source=URL,
        note='Seasonally adjusted hourly earnings of all employees. Food manufacturing is a prepared-foods wage proxy, not avocado harvesting/packing wages; total-private series is broad macro context.')

if __name__=='__main__':run()
