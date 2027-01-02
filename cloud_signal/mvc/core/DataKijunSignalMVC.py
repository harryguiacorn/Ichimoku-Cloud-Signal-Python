import logging
from abc import ABC, abstractmethod

import numpy as np
import pandas as pd

from cloud_signal.mvc.core._csv_utils import write_latest_row

logger = logging.getLogger(__name__)


class DataOHLC(ABC):
    @abstractmethod
    def readLocalCsvData(self, symbols, __csvPath):
        pass


class DataKijunSignal(DataOHLC):
    def __init__(self, __symbol, __csvPath, __use_datetime_format=False):
        self.symbol = __symbol
        self.csvPath = __csvPath
        self.use_datetime_format = __use_datetime_format

    def setupPd_use_datetime_format(
        self, csvSuffix="_kijun.csv", folderPath="data/"
    ):
        # pd.set_option("display.max_rows", None)  # print every row for debug
        # pd.set_option(
        #     "display.max_columns", None
        # )  # print every column for debug

        try:
            __path = self.csvPath + self.symbol + csvSuffix
            __data = pd.read_csv(__path)
            if __data.empty:  # Check if the DataFrame is empty
                logger.info(f"CSV file is empty{__path}")
            else:
                # print(__path)
                # print(__data.Datetime)
                __data.index = __data.Datetime
                __data["Returns"] = self.getReturn(
                    __data["Close"], __data["Close"].shift(1)
                ).round(4)
                # print(__data["Returns"])
                __data["Kijun Direction"] = self.getKijunDirection(
                    __data["kijun_sen"], __data["kijun_sen"].shift(1)
                )
                __data["Kijun Signal Count"] = self.getKijunSignalCount(
                    __data["Kijun Direction"]
                )

                # drop chikou_span because it creates na values
                # for 26 periods from last date
                __data = __data.drop("chikou_span", axis=1)
                __data = __data.dropna()

                # convert float64 to int64
                __data["Kijun Direction"] = __data["Kijun Direction"].astype(
                    "int64"
                )
                __data["Kijun Signal Count"] = __data[
                    "Kijun Signal Count"
                ].astype("int64")

                self.setColumnsSaveCsv_use_datetime_format(__data)
                # print(__data)
        except pd.errors.EmptyDataError:
            logger.info(f"CSV file is empty{__path}")
        except FileNotFoundError:
            logger.info(f"Error: {__path} not found")

    def setupPd(self, csvSuffix="_kijun.csv", folderPath="data/"):
        # pd.set_option("display.max_rows", None)  # print every row for debug
        # pd.set_option(
        #     "display.max_columns", None
        # )  # print every column for debug
        try:
            __path = self.csvPath + self.symbol + csvSuffix
            __data = pd.read_csv(__path)
            if __data.empty:  # Check if the DataFrame is empty
                logger.info(f"CSV file is empty{__path}")
            else:
                # print(__data.Date)
                __data.index = __data.Date
                __data["Returns"] = self.getReturn(
                    __data["Close"], __data["Close"].shift(1)
                ).round(4)
                __data["Kijun Direction"] = self.getKijunDirection(
                    __data["kijun_sen"], __data["kijun_sen"].shift(1)
                )
                __data["Kijun Signal Count"] = self.getKijunSignalCount(
                    __data["Kijun Direction"]
                )

                # drop chikou_span because it creates na values
                # for 26 periods from last date
                __data = __data.drop("chikou_span", axis=1)
                __data = __data.dropna()

                # convert float64 to int64
                __data["Kijun Direction"] = __data["Kijun Direction"].astype(
                    "int64"
                )
                __data["Kijun Signal Count"] = __data[
                    "Kijun Signal Count"
                ].astype("int64")

                self.setColumnsSaveCsv(__data)
        except pd.errors.EmptyDataError:
            logger.info(f"CSV file is empty{__path}")
        except FileNotFoundError:
            logger.info(f"Error: {__path} not found")

    def getKijunSignalCount(self, __kijunDirectionList):
        """Consecutive bars in the same Kijun direction.

        A NaN bar leaves the direction unchanged but makes the rest of that
        run's counts NaN. Directions are +1/-1; anything else falls back to
        the reference loop.
        """
        values = pd.Series(__kijunDirectionList).to_numpy(dtype=float)
        valid = ~np.isnan(values)
        if not np.isin(values[valid], (1.0, -1.0)).all():
            return self._kijun_signal_count_loop(pd.Series(values))

        counts = np.full(len(values), np.nan)
        positions = np.flatnonzero(valid)
        if positions.size == 0:
            return counts.tolist()
        directions = values[valid]
        compact = np.arange(directions.size)
        breaks = np.ones(directions.size, dtype=bool)
        breaks[1:] = directions[1:] != directions[:-1]
        starts = np.maximum.accumulate(np.where(breaks, compact, 0))
        gaps = np.zeros(directions.size, dtype=bool)
        gaps[1:] = ~breaks[1:] & (np.diff(positions) > 1)
        cumulative_gaps = np.cumsum(gaps)
        gaps_at_start = np.maximum.accumulate(
            np.where(breaks, cumulative_gaps, 0)
        )
        counts[positions] = np.where(
            cumulative_gaps > gaps_at_start, np.nan, compact - starts + 1
        )
        return counts.tolist()

    @staticmethod
    def _kijun_signal_count_loop(directions):
        result = []
        count = None
        current = None
        for value in directions:
            if pd.isna(value):
                count = value
            elif current is None:
                current = value
                count = 1
            elif value != current:
                current = -current
                count = 1
            else:
                count += 1
            result.append(count)
        return result

    def getKijunDirection(self, __curKijun, __preKijun):
        current = __curKijun.to_numpy()
        previous = __preKijun.to_numpy()
        valid = ~pd.isna(current) & ~pd.isna(previous)
        direction_updates = np.full(len(current), np.nan)
        direction_updates[valid & (current > previous)] = 1
        direction_updates[valid & (current < previous)] = -1
        directions = (
            pd.Series(direction_updates).ffill().to_numpy(copy=True)
        )
        directions[~valid] = np.nan
        return directions.tolist()

    def getReturn(self, __curClose, __preClose):
        return __curClose / __preClose - 1

    def setColumnsSaveCsv(self, __data, csvSuffix="_kijunCount.csv"):
        header = ["Date", "Kijun Direction", "Kijun Signal Count"]
        __data.to_csv(
            self.csvPath + self.symbol + csvSuffix, columns=header, index=False
        )
        write_latest_row(
            __data[header], self.csvPath + self.symbol + csvSuffix
        )

    def setColumnsSaveCsv_use_datetime_format(
        self, __data, csvSuffix="_kijunCount.csv"
    ):
        header = ["Datetime", "Kijun Direction", "Kijun Signal Count"]
        __data.to_csv(
            self.csvPath + self.symbol + csvSuffix, columns=header, index=False
        )
        write_latest_row(
            __data[header], self.csvPath + self.symbol + csvSuffix
        )

    def readLocalCsvData(self, symbols, __csvPath):
        pass

    def main(self):
        if self.use_datetime_format is False:
            self.setupPd(
                "_ichimokuTapy.csv"
            )  # _ichimokuPlotly _ichimokuTapy _ichimokuFinta
        else:
            self.setupPd_use_datetime_format(
                "_ichimokuTapy.csv"
            )  # _ichimokuPlotly _ichimokuTapy _ichimokuFinta


class Model:
    def __init__(
        self, __csvPath, __assetListPath, __use_datetime_format=False
    ):
        self.csvPath = __csvPath
        self.assetListPath = __assetListPath
        self.use_datetime_format = __use_datetime_format
        self.symbols = None
        self.dataOHLC = None

    @property
    def use_datetime_format(self):
        return self.__use_datetime_format

    @use_datetime_format.setter
    def use_datetime_format(self, __use_datetime_format):
        self.__use_datetime_format = __use_datetime_format

    @property
    def symbol(self):
        return self.__symbol

    @symbol.setter
    def symbol(self, __symbol):
        self.__symbol = __symbol

    @property
    def csvPath(self):
        return self.__csvPath

    @csvPath.setter
    def csvPath(self, __csvPath):
        self.__csvPath = __csvPath

    @property
    def assetListPath(self):
        return self.__assetListPath

    @assetListPath.setter
    def assetListPath(self, __assetListPath):
        self.__assetListPath = __assetListPath

    def readAssetList(self, __csvPath, __colName="symbol"):
        df = pd.read_csv(__csvPath)

        # Remove any slashes from the 'symbol' column
        df[__colName] = df[__colName].str.replace("/", "", regex=False)

        # print(df.to_string())
        l_symbol = df[__colName].tolist()
        self.symbols = l_symbol
        return l_symbol

    def readLocalCsvData(self, symbols, __csvPath):
        __dict_df = {}
        for __symbol in symbols:
            try:
                __filePath = __csvPath + __symbol + ".csv"
                __df = pd.read_csv(__filePath)
                __dict_df[__symbol] = __df
            except FileNotFoundError:
                logger.info(f"Error: {__filePath} not found")
                continue
        return __dict_df

    def getBatchLocalData(self):
        self.dataOHLC = self.readLocalCsvData(self.symbols, self.csvPath)

    def getIndividualSymbolData(self):
        for __symbol, __value in self.dataOHLC.items():
            # print(__symbol, self.csvPath)
            dataP = DataKijunSignal(
                __symbol, self.csvPath, self.use_datetime_format
            )
            dataP.main()
        logger.info("Kijun count csv files are created\n")


class Control:
    def __init__(self, model, view):
        self.model = model
        self.view = view

    def getAssetList(self):
        self.model.readAssetList(self.model.assetListPath)

    def showAssetList(self):
        __dict_symbols = self.model.readAssetList(self.model.assetListPath)
        self.view.showAssetList(__dict_symbols)

    def getDataOHLC(self):
        self.model.getDataOHLC()

    def getBatchLocalData(self):
        self.model.getBatchLocalData()

    def getIndividualSymbolData(self):
        self.model.getIndividualSymbolData()

    def main(self):
        logger.info("-------- Generating Kijun Signals --------")
        self.getAssetList()
        self.getBatchLocalData()
        self.getIndividualSymbolData()


class View:
    def __init__(self):
        pass


if __name__ == "__main__":
    _model = Model("data/futurescurrency/w/", "asset_list/FuturesCurrency.csv")
    _control = Control(_model, View())
    _control.main()
