# Official data staging

Place the official ESA Swarm files under `data/raw/` and update `selection.json`
only after product and quality screening. The experiment currently contains no
ESA observations, so it has no measured validation results yet.

## Required products

- Three independent `SW_OPER_SP3{A,B,C}COM_2_...ZIP` files per spacecraft,
  covering three distinct days. Each contains the 10 s SP3c position and
  velocity series.
- The matching official `SW_OPER_SP3{A,B,C}VAL_2_...` quality report for every
  selected interval.
- Exactly three accepted epochs per spacecraft, on distinct GPS calendar days
  (nine intervals total in protocol v1).
  Each forecast window must have continuous 10 s data through a complete
  osculating orbit.
- One IERS `finals2000A.all` file. The Windows launcher downloads it from the
  official IERS HTTPS endpoint when it is absent, then the run manifest stores
  its SHA-256 hash.

The official Swarm product catalogue documents the SP3xCOM_2_ frame as ITRF,
time tags as GPS, sample spacing as 10 s, position units as km, velocity units
as dm/s, and SP3xVAL_2_ as the quality indicator. Files are distributed in the
ESA Swarm Data Dissemination System. Consult the [product catalogue](https://swarm-disc.github.io/product-catalogue-tools/SW_SP3xCOM_2_.html),
the [dataset DOI](https://doi.org/10.57780/esa-8579355), and the
[ESA Swarm DISS](https://swarm-diss.eo.esa.int/#swarm/Level2daily/Latest_baselines/POD/RD).
ESA's DISS states that access is governed by its Data Policy and product Terms
& Conditions. Do not automate access until the data user has reviewed and
accepted the current terms.

## Review each interval

For each spacecraft/day, inspect the matching SP3xVAL_2_ report and confirm the
selected continuous arc has no reported maneuver, quality anomaly, or rejected
state. Record a concise, evidence-based note; do not infer quality from a smooth
looking trajectory alone. The script enforces filename pairing, product
integrity, exact 10 s cadence across every forecast window, and a human-recorded
`quality_decision: "accepted"`.

`selection.json` interval example (paths are relative to this experiment
directory):

```json
{
  "spacecraft": "A",
  "sp3_file": "data/raw/SW_OPER_SP3ACOM_2__YYYYMMDD...ZIP",
  "quality_file": "data/raw/SW_OPER_SP3AVAL_2__YYYYMMDD...ZIP",
  "gps_epoch": "YYYY-MM-DDTHH:MM:SS",
  "quality_decision": "accepted",
  "quality_notes": "Report section/page and the checks supporting this clean arc."
}
```

Repeat for three distinct dates per spacecraft (nine records total), then set
top-level `status` to `ready`. Keep the source product names and archive bytes
unchanged. Raw ESA products are not copied into the Git repository by the
experiment; the result manifest records their file names and SHA-256 hashes.
