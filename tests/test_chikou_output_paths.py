import pandas as pd

from cloud_signal import sector_pages


def test_spdr_sector_chikou_pages_read_and_write_sum_directory(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    holdings_dir = tmp_path / "asset_list" / "SPDR_ETF"
    sum_dir = tmp_path / "output" / "sum"
    holdings_dir.mkdir(parents=True)
    sum_dir.mkdir(parents=True)
    (holdings_dir / "index-holdings-xlc.csv").write_text(
        "Sector holdings\nSymbol\nTEST\n",
        encoding="utf-8",
    )
    pd.DataFrame(
        {
            "Symbol": ["TEST", "OTHER"],
            "Name": ["Test Co", "Other Co"],
            "1D Chikou Count": [4, 2],
        }
    ).to_csv(sum_dir / "SPX500-chikou-merged.csv", index=False)

    sector_pages.spdr_sector_pages()

    sector_output = sum_dir / "SPDR_ETF-XLC-chikou-merged.csv"
    assert sector_output.exists()
    assert pd.read_csv(sector_output)["Symbol"].tolist() == ["TEST"]
    assert (sum_dir / f"{sector_output.name}.html").exists()
    # No other holdings lists exist, so no other sector pages are written.
    assert sorted(p.name for p in sum_dir.glob("SPDR_ETF-*.csv")) == [
        sector_output.name
    ]


def test_filtered_scan_keeps_list_order_and_skips_missing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "source.csv"
    pd.DataFrame(
        {"Symbol": ["A", "B", "C"], "Total Score Sum": [1, 2, 3]}
    ).to_csv(source, index=False)
    pages = []
    monkeypatch.setattr(
        sector_pages,
        "generate_cloud_and_tk_cross_pages",
        lambda path, title: pages.append((path, title)),
    )

    result = sector_pages.filtered_scan(
        ["C", "Z", "A"], source, tmp_path / "out" / "x.csv", "Title"
    )

    assert result["Symbol"].tolist() == ["C", "A"]
    assert pages == [(tmp_path / "out" / "x.csv", "Title")]
