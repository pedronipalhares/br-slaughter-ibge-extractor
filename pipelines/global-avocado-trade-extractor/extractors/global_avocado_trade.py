"""EU monthly avocado imports and annual exporter supply from official trade APIs."""
from __future__ import annotations

from datetime import date
import time
import pandas as pd
from import_utils import _ensure_utils_import
from produce_sources.common import get, publish

EU_URL='https://ec.europa.eu/eurostat/api/comext/dissemination/statistics/1.0/data/DS-045409'
ORIGINS=('MX','PE','CO','KE','ZA','CL','DO','GT','NZ','MA','IL','TZ','US')
EXPORTERS={484:'Mexico',604:'Peru',170:'Colombia',152:'Chile',404:'Kenya',710:'South Africa',320:'Guatemala',214:'Dominican Republic'}


def parse_jsonstat(payload):
    identifiers=payload['id'];sizes=payload['size'];dimensions=payload['dimension']
    categories=[]
    for name in identifiers:
        idx=dimensions[name]['category']['index']
        categories.append([k for k,v in sorted(idx.items(),key=lambda kv:kv[1])])
    values=payload.get('value',{})
    values=enumerate(values) if isinstance(values,list) else values.items()
    rows=[]
    for index,value in values:
        if value is None:
            continue
        offset=int(index);coord=[]
        for size in reversed(sizes):
            coord.append(offset%size);offset//=size
        row={name:categories[i][j] for i,(name,j) in enumerate(zip(identifiers,reversed(coord)))}
        row['VALUE']=value;rows.append(row)
    return pd.DataFrame(rows)


def fetch_eu(start='2020-01'):
    frames=[]
    for origin in ORIGINS:
        for indicator in ('QUANTITY_IN_100KG','VALUE_IN_EUROS'):
            response=get(EU_URL,params={'lang':'EN','freq':'M','reporter':'EU27_2020','partner':origin,
                         'product':'08044000','flow':'1','indicators':indicator,'sinceTimePeriod':start},timeout=150)
            frame=parse_jsonstat(response.json())
            if not frame.empty:
                frame['PUBLISHED_DATE']=response.json().get('updated','')
                frames.append(frame)
    if not frames:
        raise RuntimeError('Eurostat avocado imports returned no observations')
    data=pd.concat(frames,ignore_index=True)
    data=data[data.time>=start]
    data['DATE']=data.time+'-01';data['ORIGIN']=data.partner
    data['METRIC']=data.indicators.map({'QUANTITY_IN_100KG':'IMPORT_KG','VALUE_IN_EUROS':'IMPORT_VALUE_EUR'})
    data['UNIT']=data.indicators.map({'QUANTITY_IN_100KG':'KG','VALUE_IN_EUROS':'EUR'})
    data.loc[data.indicators=='QUANTITY_IN_100KG','VALUE']*=100
    data['MARKET']='EU27';data['SOURCE']='Eurostat Comext DS-045409 CN08044000'
    return data[['DATE','ORIGIN','MARKET','METRIC','VALUE','UNIT','PUBLISHED_DATE','SOURCE']]


def parse_comtrade(payload,name):
    rows=[]
    for r in payload.get('data',[]):
        if str(r.get('cmdCode'))!='080440' or int(r.get('partnerCode',-1))!=0:
            continue
        rows.append({'DATE':f"{r['refYear']}-12-31",'ORIGIN':name,'FLOW':'Exports to world',
                     'VALUE_USD':r.get('primaryValue'),'NET_WEIGHT_KG':r.get('netWgt'),
                     'WEIGHT_ESTIMATED':r.get('isNetWgtEstimated'),'REPORTED':r.get('isReported'),
                     'SOURCE':'UN Comtrade HS080440 annual preview'})
    return pd.DataFrame(rows)


def run():
    eu=publish(fetch_eu(),'EU_AVOCADO_IMPORTS_MONTHLY',keys=['DATE','ORIGIN','MARKET','METRIC'],numeric=['VALUE'],
               source=EU_URL,note='EU27 extra-EU imports from selected major origins. CN08044000 includes fresh or dried avocados; intra-EU re-exports are not added to this aggregate.')
    frames=[]
    # Annual exports provide structural origin supply; they are never added to destination imports.
    for reporter,name in EXPORTERS.items():
        for year in range(2020,date.today().year):
            payload=get('https://comtradeapi.un.org/public/v1/preview/C/A/HS',params={'period':str(year),
                        'reporterCode':reporter,'cmdCode':'080440','flowCode':'X','partnerCode':0},timeout=90).json()
            frame=parse_comtrade(payload,name)
            if not frame.empty:
                frames.append(frame)
            time.sleep(1.1)
    if not frames:
        raise RuntimeError('UN Comtrade avocado exports contain no observations')
    annual=publish(pd.concat(frames,ignore_index=True),'GLOBAL_AVOCADO_EXPORTS_ANNUAL',keys=['DATE','ORIGIN','FLOW'],
                   numeric=['VALUE_USD','NET_WEIGHT_KG'],source='UN Comtrade',
                   note='Annual HS080440 selected-origin exports to world; reported and weight-estimation flags retained. Customs unit values are not spot fruit prices; missing years are not zero.')
    return eu,annual

if __name__=='__main__':
    run()
