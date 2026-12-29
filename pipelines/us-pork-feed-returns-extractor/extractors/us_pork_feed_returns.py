"""Iowa State's monthly farrow-to-finish budget by finished-hog sale month."""

from io import BytesIO

import pandas as pd
import requests

from import_utils import save_dataset

SOURCE = "https://estimatedreturns.econ.iastate.edu/files/inline-files/farrow_to_finish_excel.xlsx"
OUTPUT = "US_PORK_FEED_RETURNS.csv"
LABELS = {
    "Total profit (loss), $/hd": ("profit", "USD/head"),
    "Breakeven price, $/carcass cwt": ("breakeven_carcass", "USD/dressed cwt"),
    "Selling price, $/carcass cwt": ("sale_price", "USD/dressed cwt"),
    "Corn, $/hd": ("corn", "USD/head"),
    "Soybean meal, $/hd": ("soybean_meal", "USD/head"),
    "Dried distiller grain, $/hd": ("ddgs", "USD/head"),
    "feed subtotal": ("feed_cost", "USD/head"),
    "Total Costs, $/hd": ("total_cost", "USD/head"),
    "Death loss, $/hd": ("death_loss", "USD/head"),
}


def parse(workbook):
    labels = workbook.iloc[:, 1].map(lambda value: "" if pd.isna(value) else str(value).strip())
    sale_month = labels[labels.eq("Sale Month")].index.item()
    feed_start = labels[labels.eq("Feed costs")].index.item()
    nonfeed_start = labels[labels.eq("Nonfeed costs")].index.item()
    feed_subtotal = labels[labels.eq("Total, $/hd") & (labels.index > feed_start)
                           & (labels.index < nonfeed_start)].index.item()
    labels.at[feed_subtotal] = "feed subtotal"
    periods = pd.to_datetime(workbook.iloc[sale_month, 2:], errors="coerce")
    frames = []
    for label, (series, unit) in LABELS.items():
        row = labels[labels.eq(label)].index.item()
        values = pd.to_numeric(workbook.iloc[row, 2:], errors="coerce")
        frames.append(pd.DataFrame({"DATE": periods, "SERIES": series, "UNIT": unit, "VALUE": values}))
    frame = pd.concat(frames, ignore_index=True).dropna(subset=["DATE", "VALUE"])
    if len(frame) < 1200 or frame.duplicated(["DATE", "SERIES"]).any():
        raise ValueError("Unexpected Iowa State hog budget coverage or period overlap")
    return frame.sort_values(["DATE", "SERIES"])


def run():
    response = requests.get(SOURCE, timeout=(8, 25))
    response.raise_for_status()
    return parse(pd.read_excel(BytesIO(response.content), header=None))


if __name__ == "__main__":
    data = run()
    print(f"{OUTPUT}: {len(data)} rows -> {save_dataset(data, OUTPUT)}")
