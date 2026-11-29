# Official data and selection

## Source records used by the current selection

The user confirmed acceptance of the current ESA data terms before acquisition.
Nine official ESA `SW_OPER_SP3{A,B,C}COM_2_...ZIP` orbit archives and their nine
matching `SW_OPER_SP3{A,B,C}VAL_2_...ZIP` quality reports are currently staged in
`raw/`. They cover 2014-01-11, 2016-01-11 and 2018-01-11 GPST for each spacecraft
A, B and C. The selected epoch is 00:00:00 GPST on each product day.

The complete source filenames, quality review, decisions and selected epochs are
recorded in [`selection.json`](selection.json). At each of the nine intervals,
the associated report has `Product_Err=0` and `Quality_Indicator=000`. Pages 2
and 6 were reviewed visually; no obvious discontinuity was seen. Each COM file
parses to 8640 valid states at 10-second cadence, with no gaps. The VAL report
does not supply a definitive maneuver flag, so the review is screening evidence,
not proof of maneuver-free flight.

ESA catalog metadata documents ITRF, GPS time, 10-second spacing, positions in
km, and velocities in dm/s. The received archives use `#dV` headers and fixed
width SP3 numeric fields. The experiment parses the observed header and fields
directly instead of rewriting the official product.

## Earth-orientation data

The experiment uses the official IERS `finals2000A.all` file. The current local
copy is in `eop/finals2000A.all`; its observed SHA-256 is
`341B52348EA8CE02CA137744A7072C60504FC27D69A2A57B02D891DAAA8CCFE4` and the
official directory lists a 3.61 MB file. The run manifest repeats the hash and
source URL. If the file is not staged, the runner downloads it over HTTPS from
IERS.

## Reproducing this selection

Raw archives and EOP data remain local and are intentionally not committed to
Git. For an exact repeat, obtain the filenames already listed in `selection.json`
from the [ESA Swarm DISS](https://swarm-diss.eo.esa.int/#swarm/Level2daily/Latest_baselines/POD/RD),
verify their hashes against the generated `run_manifest.json`, and preserve the
original archive bytes. The ESA [SP3xCOM_2_ product catalogue](https://swarm-disc.github.io/product-catalogue-tools/SW_SP3xCOM_2_.html)
and [dataset DOI](https://doi.org/10.57780/esa-8579355) describe the source
products.

If creating a new selection, require three distinct GPST calendar days per
spacecraft and a continuous SP3 arc through one complete osculating orbit.
Review the corresponding official VAL report, record the evidence and its
limits in `selection.json`, and preserve the preregistered protocol thresholds.
