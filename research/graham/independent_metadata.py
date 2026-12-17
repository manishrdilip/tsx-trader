"""Supplement audited holdings with current archived sector labels."""


def sector_map(source, symbols):
    """Return usable labels from the saved EODHD General metadata.

    Labels describe the archived vendor snapshot. This archive has no series
    of sector classifications as known on historical decision dates.
    """
    labels = {}
    for symbol in sorted(set(symbols)):
        manifest = source._object(f"fundamentals/{symbol}")
        if manifest["status"] != "saved":
            continue
        payload = source._data(manifest)
        general = payload.get("General") or {}
        sector = general.get("Sector")
        if isinstance(sector, str):
            sector = sector.strip()
            if sector and sector.casefold() not in {"n/a", "na", "none", "unknown", "-"}:
                labels[symbol] = sector
    return labels
