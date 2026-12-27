import pandas as pd

from cloud_signal import sector_pages


def test_spdr_sector_chikou_pages_read_and_write_sum_directory(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    sum_dir = tmp_path / "output" / "sum"
    sum_dir.mkdir(parents=True)
    (tmp_path / "asset_list").mkdir()
    pd.DataFrame(
        {"symbol": ["TEST"], "name": ["Test Co"], "sector": ["Communication Services"]}
    ).to_csv(tmp_path / "asset_list" / "SPX500.csv", index=False)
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
    assert (tmp_path / "scans" / "xlc" / "chikou.html").exists()
    # No other sector has companies, so no other sector pages are written.
    assert sorted(p.name for p in sum_dir.glob("SPDR_ETF-*.csv")) == [
        sector_output.name
    ]


def test_sector_members_group_the_sp500_by_gics_sector(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "asset_list").mkdir()
    pd.DataFrame(
        {
            "symbol": ["AAPL", "BRK-B", "JPM", "MSFT"],
            "name": ["Apple", "Berkshire", "JPMorgan", "Microsoft"],
            "sector": ["Information Technology", "Financials", "Financials", "Information Technology"],
        }
    ).to_csv(tmp_path / "asset_list" / "SPX500.csv", index=False)

    members = sector_pages.sector_members()

    assert members == {"Financials": ["BRK-B", "JPM"], "Information Technology": ["AAPL", "MSFT"]}


def test_every_sector_etf_maps_to_a_gics_sector_in_the_sp500_list():
    from cloud_signal.paths import PROJECT_ROOT

    listing = pd.read_csv(PROJECT_ROOT / "asset_list" / "SPX500.csv")
    sectors = set(listing["sector"].dropna())
    assert {gics for _, _, gics in sector_pages.ETF_SECTORS} == sectors
    # Every S&P 500 company lands on exactly one sector page.
    assert listing["sector"].notna().all()


def test_sector_pages_are_skipped_without_a_sector_column(tmp_path, monkeypatch, caplog):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "asset_list").mkdir()
    pd.DataFrame({"symbol": ["A"], "name": ["A Co"]}).to_csv(
        tmp_path / "asset_list" / "SPX500.csv", index=False
    )

    sector_pages.spdr_sector_pages()

    assert "no sector column" in caplog.text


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
