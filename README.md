# Asterism Public Data

This repository republishes public Korean road-name address data and official Korean public holidays.

- Road-name addresses: [MOIS address data portal](https://business.juso.go.kr/jst/jstAddressDownload?menu=1). The `address-data-v1` release contains a full snapshot, daily changes, `manifest.json` and `source-receipt.json`. ZIP filenames include their SHA-256 digests.
- Public holidays: [KASI Special Day Information API](https://www.data.go.kr/data/15012690/openapi.do). Published as `data/holidays.json`.

Both workflows use GitHub-hosted Ubuntu. The address workflow refreshes the verified public release on its schedule. For holiday refresh, configure `KASI_SERVICE_KEY` as an Actions secret and set `PUBLIC_DATA_REFRESH_ENABLED` to `true`. Leave `JUSO_LINKAGE_MODE` unset for the public address source. The optional `staging` mode uses its own secret and never publishes linkage data.
