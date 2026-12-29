"""USDA origin-specific weekly shipments and daily avocado crossings."""
from __future__ import annotations
from datetime import datetime
import re
import pandas as pd

from import_utils import _ensure_utils_import
from produce_sources.ams import CROPS, collect, field, pull, rows, window_start, windows
from produce_sources.common import numeric, publish


def header_weeks(header):
    narrative = field(header, 'report_narrative')
    match = re.search(r'weeks ending\s+(.*?)\s+in\s+that\s+order', narrative, re.I | re.S)
    unit = re.search(r'([\d,]+)[- ]pound units', narrative, re.I)
    if not match or not unit:
        raise ValueError('AMS movement reference weeks or pound units could not be identified')
    years = re.findall(r'20\d{2}', match.group(1))
    without_years = re.sub(r'\b20\d{2}\b','',match.group(1))
    tokens=re.findall(r'(?:([A-Z][a-z]+)\s+)?(\d{1,2})\b',without_years)
    pieces=[];month_name=None
    for month_label,day in tokens:
        month_name=month_label or month_name
        if not month_name: raise ValueError('AMS movement missing initial month')
        pieces.append((f'{month_name} {day}',''))
    if len(pieces) != 3 or not years:
        raise ValueError('AMS movement narrative no longer gives three explicit reference weeks')
    last_month = datetime.strptime(pieces[-1][0], '%B %d').month
    report_day=pd.to_datetime(field(header,'report_begin_date')) if field(header,'report_begin_date') else None
    # Some New Year reports misprint the prior year for January. Use the
    # dated report to identify the most recent past occurrence, retaining text.
    end_year = (report_day.year-int(last_month>report_day.month)) if report_day is not None else int(years[-1])
    dates = []
    for label, explicit_year in pieces:
        month = datetime.strptime(label, '%B %d').month
        year = int(explicit_year) if explicit_year else end_year - int(month > last_month)
        dates.append(pd.Timestamp(f'{label} {year}').strftime('%Y-%m-%d'))
    if report_day is not None and not 0<=(report_day-pd.Timestamp(dates[-1])).days<=14:
        raise ValueError('AMS reference week inconsistent with dated report')
    return dates, float(unit.group(1).replace(',', ''))


def parse_weekly(details, headers):
    dates = {field(h,'report_begin_date'): header_weeks(h) for h in headers}
    output = []
    for r in sorted(details,key=lambda r:pd.to_datetime(field(r,'report_date'))):
        if field(r,'commodity') not in CROPS:
            continue
        reference = dates.get(field(r,'report_begin_date'))
        if reference is None:
            raise ValueError('AMS movement observation has no matching dated report header')
        weeks, pounds = reference
        for slot, day in zip((3,2,1), weeks):
            val = numeric(field(r,f'shipments_week{slot}'))
            if val is None:
                continue
            output.append({'DATE':day,'COMMODITY':field(r,'commodity'),'DISTRICT':field(r,'district'),
                           'SHIPMENT_TYPE':field(r,'shipment_type'),'SHIPMENTS_SOURCE_UNITS':val,
                           'POUNDS_PER_SOURCE_UNIT':pounds,'VOLUME_LB':val*pounds,
                           'REPORT_DATE':field(r,'report_date'),'PUBLISHED_DATE':field(r,'published_date'),
                           'MOVEMENT_TONE':field(r,'movement_tone'),'SOURCE':'USDA AMS FVWTRDS',
                           'SOURCE_UNIT_EXCEPTION_NOTES':field(r,'shipment_comment_type'),
                           'REFERENCE_DATE_METHOD':'Month/day from narrative; year anchored to dated report'})
    return pd.DataFrame(output)


DAILY_DIMS=['COMMODITY','REPORT_ID','DISTRICT','ORIGIN','PACKAGE','IMPORT_EXPORT_FLAG',
            'TRANSPORT_MODE','VARIETY','ORGANIC','ENVIRONMENT','PROPERTIES']


def parse_daily(records, adjustments=False):
    output=[]
    for r in records:
        amount=numeric(field(r,'1 lb units'))
        if amount is None:
            continue
        flag=field(r,'adjustment_flag')
        if bool(flag)!=adjustments:
            continue
        output.append({'DATE':field(r,'report_date') if adjustments else field(r,'report_begin_date'),'COMMODITY':field(r,'commodity'),
                       'REPORT_ID':field(r,'slug_id'),'DISTRICT':field(r,'district'),
                       'ORIGIN':field(r,'origin'),'PACKAGE':field(r,'package'),
                       'IMPORT_EXPORT_FLAG':field(r,'import_export_flag'),
                       'TRANSPORT_MODE':field(r,'transport_mode'),'VARIETY':field(r,'variety'),
                       'ORGANIC':field(r,'organic'),'ENVIRONMENT':field(r,'environment'),
                       'PROPERTIES':field(r,'properties'),'REPORT_DATE':field(r,'report_date'),
                       'ADJUSTMENT_FLAG':flag,'ADJUSTMENT_TARGET_DATE':field(r,'adjustment_date'),
                       'ADJUSTMENT_NOTES':field(r,'adjustments'),
                       'VOLUME_LB':amount,'PACKAGE_COUNT':numeric(field(r,'package_count')),
                       'PUBLISHED_DATE':field(r,'published_date'),'SOURCE':field(r,'report_title')})
    return pd.DataFrame(output)


def run():
    details, headers = [], []
    for begin, end in windows(window_start('US_PRODUCE_MOVEMENT_WEEKLY')):
        headers += rows(pull('1662',begin,end,section='Report Header'))
        for crop in CROPS:
            details += rows(pull('1662',begin,end,crop))
    weekly=publish(parse_weekly(details,headers),'US_PRODUCE_MOVEMENT_WEEKLY',
                   keys=['DATE','COMMODITY','DISTRICT','SHIPMENT_TYPE'],
                   numeric=['SHIPMENTS_SOURCE_UNITS','POUNDS_PER_SOURCE_UNIT','VOLUME_LB'],
                   source='USDA AMS FVWTRDS',note='Origin-specific weekly reported movements. Reference weeks and unit multiplier parsed from each official report narrative. Later reports revise overlapping weeks; not a comprehensive customs total.')
    records=collect(['3123','3125','2899','3031'],'US_AVOCADO_CROSSINGS_DAILY',crops=('Avocados',))
    daily=parse_daily(records)
    if daily.empty:
        raise RuntimeError('AMS daily avocado movement has no numeric observations')
    daily=publish(daily,'US_AVOCADO_CROSSINGS_DAILY',keys=['DATE',*DAILY_DIMS],
                  numeric=['VOLUME_LB','PACKAGE_COUNT'],source='USDA AMS daily movement',
                  note='Daily source-period reported pounds; keep transport, flow, organic and variety dimensions. ASW add/subtract/week-ending rows are in a separate archive, not added to daily amounts. Do not sum with weekly movements or Census imports.')
    adjusted=parse_daily(records,adjustments=True)
    if not adjusted.empty:
        adjusted=publish(adjusted,'US_AVOCADO_MOVEMENT_ADJUSTMENTS',
                     keys=['DATE',*DAILY_DIMS,'ADJUSTMENT_FLAG','ADJUSTMENT_TARGET_DATE'],numeric=['VOLUME_LB','PACKAGE_COUNT'],
                     source='USDA AMS daily movement adjustment rows',
                     note='Source correction/weekly aggregates archived on report date with target date and add/subtract flags. Not additional daily shipments; avoid adding these rows to daily or weekly volumes.')
    return weekly,daily,adjusted

if __name__ == '__main__':
    run()
