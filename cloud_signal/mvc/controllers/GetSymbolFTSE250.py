import logging

import pandas as pd

from cloud_signal.mvc.controllers._wikipedia import read_wikipedia_tables

logger = logging.getLogger(__name__)


class Model:
    def __init__(self, __url, __fileNameCSV, __readHtmlMatch="") -> None:
        self.url = __url
        self.fileNameCSV = __fileNameCSV
        self.readHtmlMatch = __readHtmlMatch
        self.df_list = None
        self.df = pd.DataFrame
        self._using_cached_symbols = False

    @property
    def df_list(self):
        return self.__df_list

    @df_list.setter
    def df_list(self, __df_list):
        self.__df_list = __df_list

    def readHtml(self):
        tables, self._using_cached_symbols = read_wikipedia_tables(
            self.url, self.fileNameCSV, self.readHtmlMatch
        )
        self.df_list = tables[0]
        logger.info(f"Total symbols: {len(self.df_list)}")
        return self.df_list

    def cleanData(self):
        if self._using_cached_symbols:
            self.df = self.df_list.copy()
            return

        __df_list = self.df_list.copy()
        self.df = __df_list
        self.df = self.df.rename(
            columns={"Company": "name", "Ticker": "symbol"})

        self.df = self.df[self.df["symbol"].notna()].copy()
        self.df["symbol"] = self.df["symbol"].astype(str).str.strip()
        self.df = self.df[self.df["symbol"] != ""].copy()
        self.df["name"] = self.df["name"].astype(str).str.strip()
        self.df = self.df[self.df["name"] != ""].copy()
        # Yahoo writes share classes with a dash (e.g. BT.A -> BT-A.L).
        self.df["symbol"] = self.df["symbol"].str.replace(".", "-", regex=False) + ".L"

    def saveData(self):
        __columns = ["symbol", "name"]
        logger.info(f"Table:\n{self.df[__columns]}")
        self.df.to_csv(self.fileNameCSV, columns=__columns, index=False)
        return self.df[__columns]


class View:
    pass


class Control:
    def __init__(self, model, view) -> None:
        self.model = model
        self.view = view

    def main(self):
        self.readHtml()
        # print("self.model.df_list:\n", self.model.df_list)
        self.cleanData()
        self.saveData()

    def readHtml(self, __match=""):
        self.model.readHtml()

    def cleanData(self):
        self.model.cleanData()

    def saveData(self):
        self.model.saveData()


def main(__fetch_symbols_latest=True):
    if __fetch_symbols_latest is False:
        return
    _model = Model(
        "https://en.wikipedia.org/wiki/FTSE_250_Index",
        "asset_list/FTSE250.csv",
        "Company",
    )

    _control = Control(_model, View())
    _control.main()


if __name__ == "__main__":
    main()
