import pandas as pd
import requests
import io
import logging

logger = logging.getLogger(__name__)


class Model(object):
    def __init__(
        self,
        __url,
        __fileNameCSV,
        __readHtmlMatch="",
    ) -> None:
        self.url = __url
        self.fileNameCSV = __fileNameCSV
        self.readHtmlMatch = __readHtmlMatch
        self.df_list = None
        self.df = pd.DataFrame

    @property
    def df_list(self):
        return self.__df_list

    @df_list.setter
    def df_list(self, __df_list):
        self.__df_list = __df_list

    def readHtml(self):
        logger.info(f"Reading symbols from source: {self.url}")
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
        }
        try:
            response = requests.get(self.url, headers=headers)
            response.raise_for_status()  # Raise an error for bad status codes
            # Corrected line: Wrap the response text in StringIO
            html_string_io = io.StringIO(response.text)
            self.df_list = pd.read_html(
                html_string_io, match=self.readHtmlMatch
            )[0]
            logger.info(f"Reading symbols from source: {self.url}")
            logger.info(f"Total symbols: {len(self.df_list)}")
            return self.df_list
        except requests.HTTPError as e:
            if e.response is None or e.response.status_code != 429:
                logger.info(f"Error reading HTML: {e}")
                raise

            try:
                cached_symbols = pd.read_csv(self.fileNameCSV)
            except FileNotFoundError:
                raise RuntimeError(
                    "Wikipedia rate-limited the Russell 1000 request and "
                    f"no cached symbol list exists at {self.fileNameCSV}"
                ) from e

            required_columns = {"symbol", "name"}
            if not required_columns.issubset(cached_symbols.columns):
                raise RuntimeError(
                    "Cached Russell 1000 symbol list must contain "
                    "'symbol' and 'name' columns"
                ) from e
            if cached_symbols.empty:
                raise RuntimeError(
                    "Cached Russell 1000 symbol list is empty"
                ) from e

            self.df_list = cached_symbols.rename(
                columns={"name": "Company", "symbol": "Symbol"}
            )
            logger.warning(
                "Wikipedia rate-limited the request; using cached symbols "
                "from %s (%s symbols)",
                self.fileNameCSV,
                len(self.df_list),
            )
            return self.df_list
        except Exception as e:
            logger.info(f"Error reading HTML: {e}")
            raise

    def cleanData(self):
        __df_list = self.df_list
        self.df = __df_list
        self.df.rename(
            columns={
                "Company": "name",
                "Symbol": "symbol",
            },
            inplace=True,
        )
        self.df["symbol"] = self.df["symbol"].str.replace(
            ".", "-", regex=False
        )
        # Remove rows with missing symbols or names
        self.df = self.df.dropna(subset=["symbol", "name"])

    def saveData(self):
        __columns = ["symbol", "name"]
        # print(type(self.df))
        # print(self.df)
        # print("Table:\n", self.df[__columns].values.ravel())
        logger.info(f"Table:\n{self.df[__columns]}")
        self.df.to_csv(
            self.fileNameCSV,
            columns=__columns,
            index=False,
        )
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
        "https://en.wikipedia.org/wiki/List_of_Russell_1000_companies",
        "asset_list/Russell1000.csv",
        "Company",
    )

    _control = Control(_model, View())
    _control.main()


if __name__ == "__main__":
    main()
