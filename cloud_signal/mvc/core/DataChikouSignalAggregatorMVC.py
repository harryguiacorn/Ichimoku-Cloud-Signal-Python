"""Latest Chikou signal of every symbol in a market, for one timeframe."""

from pathlib import Path

import pandas as pd

from cloud_signal.mvc.core._aggregator import read_asset_list
from cloud_signal.mvc.core._csv_utils import read_latest_signal_data
from cloud_signal.mvc.html_creator import TableGenerator


class Model:
    def __init__(
        self,
        csvPath,
        assetListPath,
        outputPath,
        assetClassName,
        prefix,
        title=None,
        symbols=None,
    ):
        """symbols: those scanned in this run; None takes every stored signal."""
        self.csvPath = csvPath
        self.assetListPath = assetListPath
        self.outputPath = outputPath
        self.assetClassName = assetClassName
        self.prefix = prefix
        self.symbols = symbols
        market = assetClassName.rsplit("-chikou-", 1)[0]
        self.title = title or f"{market} Chikou Scan"

    def main(self):
        assets = read_asset_list(self.assetListPath, only=self.symbols)
        latest_by_symbol = read_latest_signal_data(
            assets["symbol"].tolist(), self.csvPath, "_chikouCount", "chikou"
        )
        rows = []
        date_column = "Date"
        for symbol, name in zip(assets["symbol"], assets["name"]):
            data = latest_by_symbol.get(symbol)
            if data is None or data.empty:
                continue
            latest = data.iloc[-1]
            date_column = "Datetime" if "Datetime" in data.columns else "Date"
            rows.append(
                [
                    latest[date_column],
                    symbol,
                    name,
                    latest.get("Close", pd.NA),
                    latest["Chikou Signal"],
                    latest["Chikou Signal Count"],
                    latest["Chikou State"],
                ]
            )

        columns = [
            date_column,
            "Symbol",
            "Name",
            "Close",
            f"{self.prefix} Chikou Direction",
            f"{self.prefix} Chikou Count",
            f"{self.prefix} Chikou State",
        ]
        result = pd.DataFrame(rows, columns=columns)
        if not result.empty:
            result = result.sort_values(by=f"{self.prefix} Chikou Count")
        output_dir = Path(self.outputPath)
        output_dir.mkdir(parents=True, exist_ok=True)
        csv_path = str(
            output_dir / (self.assetClassName.replace(" ", "") + ".csv")
        )
        result.to_csv(csv_path, index=False)
        return csv_path


class Control:
    def __init__(self, model, view=None):
        self.model = model
        self.view = view

    def main(self):
        csv_path = self.model.main()
        generator = TableGenerator(csv_path)
        html = generator.generate_html_table(self.model.title)
        generator.save_html_table(html, csv_path + ".html")


class View:
    pass
