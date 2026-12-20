import os

import pandas as pd

from cloud_signal.mvc.core._timeframe_merger import (
    merge_timeframe_tables,
    read_timeframe_table,
)
from cloud_signal.mvc.html_creator import TableGenerator


class Model:
    def __init__(
        self,
        input_paths,
        output_path,
        direction_count_names,
        score_names,
        title="Dow Jones 30 Chikou Multi Timeframe Scan",
    ):
        self.input_paths = input_paths
        self.output_path = output_path
        self.direction_count_names = direction_count_names
        self.score_names = score_names
        self.title = title

    def main(self):
        frames = [
            frame
            for frame in (read_timeframe_table(p) for p in self.input_paths)
            if frame is not None
        ]
        merged = merge_timeframe_tables(frames, "Chikou")

        count_columns = [
            count
            for _direction, count in self.direction_count_names
            if count in merged
        ]
        if count_columns:
            merged["Chikou Score Sum"] = (
                merged[count_columns]
                .apply(pd.to_numeric, errors="coerce")
                .fillna(0)
                .sum(axis=1)
            )
        else:
            merged["Chikou Score Sum"] = 0
        os.makedirs(os.path.dirname(self.output_path), exist_ok=True)
        merged.to_csv(self.output_path, index=False)
        html = TableGenerator(self.output_path).generate_html_table(
            self.title,
            hidden_columns=[
                direction for direction, _count in self.direction_count_names
            ],
        )
        TableGenerator(self.output_path).save_html_table(
            html, self.output_path + ".html"
        )


class Control:
    def __init__(self, model, view):
        self.model = model
        self.view = view

    def main(self):
        self.model.main()


class View:
    pass
