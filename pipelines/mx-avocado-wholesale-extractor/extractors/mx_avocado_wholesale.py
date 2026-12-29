"""SNIIM product 133 Hass Primera wholesale quotations, native MXN/kg."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from datetime import timedelta
import hashlib, os
import pandas as pd
from import_utils import _ensure_utils_import
from produce_sources.common import ROOT,get,publish
from extractors.utils import get_datasets_dir
URL='https://www.economia-sniim.gob.mx/nuevo/Consultas/MercadosNacionales/PreciosDeMercado/Agricolas/ResultadosConsultaFechaFrutasYHortalizas.aspx'
COLUMNS=['DATE','PRESENTATION','ORIGIN','MARKET','LOW_MXN_KG','HIGH_MXN_KG','FREQUENT_MXN_KG','UNIT','SOURCE']


def source_table(text):
    if '<table' in text.lower():
        tables=pd.read_html(StringIO(text))
        d=next((x for x in tables if x.shape[1]==8 and str(x.iloc[0,0]).strip()=='Fecha'),pd.DataFrame())
        if not d.empty:
            d.columns=d.iloc[0];d=d.iloc[1:].copy()
    else:
        d=pd.read_csv(StringIO(text),header=1)
    return d


def parse_sniim(text):
    d=source_table(text)
    if d.empty or 'Presentación' not in d:
        return pd.DataFrame(columns=COLUMNS)
    d=d[d['Presentación'].astype(str).str.strip().eq('Kilogramo')].copy()
    return pd.DataFrame({'DATE':pd.to_datetime(d.Fecha,dayfirst=True).dt.strftime('%Y-%m-%d'),
        'PRESENTATION':d['Presentación'],'ORIGIN':d.Origen,'MARKET':d.Destino,
        'LOW_MXN_KG':pd.to_numeric(d['Precio Mín'],errors='coerce'),
        'HIGH_MXN_KG':pd.to_numeric(d['Precio Max'],errors='coerce'),
        'FREQUENT_MXN_KG':pd.to_numeric(d['Precio Frec'],errors='coerce'),
        'UNIT':'MXN_PER_KG','SOURCE':'SNIIM product 133 Hass Primera'}).dropna(subset=['FREQUENT_MXN_KG'])


def request_window(start,end):
    cache=ROOT/'cache'/'produce'/'sniim';cache.mkdir(parents=True,exist_ok=True)
    path=cache/f'{start:%Y%m%d}-{end:%Y%m%d}.html'
    old=end<pd.Timestamp.today().normalize()-timedelta(days=90)
    params={'Destino':'Todos','DestinoId':-1,'Origen':'Todos','OrigenId':-1,'PreciosPorId':2,
            'ProductoId':133,'RegistrosPorPagina':500,'fechaInicio':start.strftime('%d/%m/%Y'),'fechaFinal':end.strftime('%d/%m/%Y')}
    text=path.read_text() if old and path.exists() else get(URL,params=params).text
    raw=source_table(text)
    if len(raw)>=500:
        if start==end:
            raise RuntimeError('SNIIM one-day response saturated; refusing truncated prices')
        mid=(start+(end-start)/2).floor('D')
        return pd.concat([request_window(start,mid),request_window(mid+timedelta(days=1),end)])
    if raw.empty and not any(t in text.lower() for t in ('no hay','no se encontraron','sin registros','fecha')):
        raise RuntimeError('SNIIM source layout changed')
    parsed=parse_sniim(text)
    if old:path.write_text(text)
    return parsed


def fetch(start,end=None):
    start=pd.Timestamp(start);end=pd.Timestamp(end or pd.Timestamp.today().date())
    dates=[]
    while start<=end:
        finish=min(start+timedelta(days=6),end);dates.append((start,finish));start=finish+timedelta(days=1)
    with ThreadPoolExecutor(max_workers=3) as pool:
        frames=list(pool.map(lambda pair:request_window(*pair),dates))
    return pd.concat(frames,ignore_index=True) if frames else pd.DataFrame(columns=COLUMNS)


def run(start=None):
    path=get_datasets_dir()/'MX_AVOCADO_WHOLESALE_DAILY.csv'
    if start is None:
        start=os.getenv('PRODUCE_START_DATE')
        if not start:start=(pd.Timestamp(pd.read_csv(path).DATE.max())-timedelta(days=21)).strftime('%Y-%m-%d') if path.exists() else '2020-01-01'
    return publish(fetch(start),'MX_AVOCADO_WHOLESALE_DAILY',keys=['DATE','PRESENTATION','ORIGIN','MARKET'],
        numeric=['LOW_MXN_KG','HIGH_MXN_KG','FREQUENT_MXN_KG'],source=URL,
        note='Hass Primera native kilogram quotes; weekly request windows split before accepting saturated responses; revision overlap preserves history.')

if __name__=='__main__':run()
