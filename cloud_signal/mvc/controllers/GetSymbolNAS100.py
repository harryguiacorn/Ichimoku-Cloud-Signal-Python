import pandas as pd
import logging

from cloud_signal.mvc.controllers._wikipedia import read_wikipedia_tables

logger = logging.getLogger(__name__)


class Model(object):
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
        try:
            frames, self._using_cached_symbols = read_wikipedia_tables(
                self.url, self.fileNameCSV, self.readHtmlMatch
            )

            if self._using_cached_symbols:
                self.df_list = frames[0]
                return self.df_list

            # Find the table containing both the 'Ticker' and 'Company' columns
            self.df_list = None
            for df in frames:
                if {"Ticker", "Company"}.issubset(df.columns):
                    self.df_list = df
                    break

            if self.df_list is None:
                raise ValueError(
                    "Unable to find the NASDAQ-100 company table with Ticker and Company columns."
                )

            logger.info(f"Reading symbols from source: {self.url}")
            logger.info(f"Total symbols: {len(self.df_list)}")
            return self.df_list
        except Exception as e:
            logger.info(f"Error reading HTML: {e}")
            raise

    def cleanData(self):
        if self._using_cached_symbols:
            self.df = self.df_list.copy()
            return

        __df_list = self.df_list
        self.df = __df_list
        self.df.rename(
            columns={"Company": "name", "Ticker": "symbol"}, inplace=True
        )
        self.df["symbol"] = self.df["symbol"].str.replace(
            ".", "-", regex=False
        )

    def saveData(self):
        __columns = ["symbol", "name"]
        # print(type(self.df))
        # print(self.df)
        logger.info(f"Table:\n{self.df[__columns]}")
        self.df.to_csv(self.fileNameCSV, columns=__columns, index=False)
        return self.df[__columns]


class View(object):
    pass


class Control(object):
    def __init__(self, model, view) -> None:
        self.model = model
        self.view = view

    def main(self):
        self.readHtml()
        # print(self.model.df_list)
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
        "https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies",
        "asset_list/Nasdaq100.csv",
        "",
    )

    _control = Control(_model, View())
    _control.main()


if __name__ == "__main__":
    main()
