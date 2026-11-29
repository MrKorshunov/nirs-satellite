# Official data and selection

## Source records used by the current selection

The user confirmed acceptance of the current ESA data terms before acquisition.
Nine official ESA `SW_OPER_SP3{A,B,C}COM_2_...ZIP` orbit archives and their nine
matching `SW_OPER_SP3{A,B,C}VAL_2_...ZIP` quality reports are currently staged in
`raw/`. They cover 2014-01-11, 2016-01-11 and 2018-01-11 GPST for each spacecraft
A, B and C. The selected epoch is 00:00:00 GPST on each product day.

For the 24-hour forecast boundary, nine next-day COM archives and their matching
VAL archives are also staged locally and listed in the run manifest. Each
boundary COM's first state closes the 24-hour interval exactly at a 10-second
cadence. The boundary VAL XML headers were checked for `Product_Err=0` and
`Quality_Indicator=000`; unlike the originally selected nine VAL reports, these
boundary plots were not reviewed visually. No archive is modified or repackaged
for redistribution.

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

## Drag and third-body inputs

Historical NASA OMNI2 yearly files were downloaded from the official
[OMNI archive](https://cdaweb.gsfc.nasa.gov/pub/data/omni/low_res_omni/extended/)
into `omni/`; their hashes, years, and derived MSIS input record hashes are
written into the run manifest and `space_weather_inputs.json`. The parser uses
3-hour ap, daily F10.7, a daily Ap24 average, and a centered 81-day F10.7 mean.
These are required only for the separate Swarm drag proxy; they are not Mission
05 spacecraft parameters.

NAIF DE430 SPK, leap-second, planetary mass, and planetary constants kernels
are staged under `spice/`. Their SHA-256 values are recorded in the run
manifest. They are used for Sun/Moon ephemerides and direct CSPICE consistency
checks. Raw ESA, OMNI and SPICE source files stay local; do not redistribute
ESA archives. Additional ESA daily files were not obtainable in this run:
anonymous FTP returned `530 Access denied`, and direct HTTPS file paths were not
available, so the registered 9 forecasts were retained unchanged.

`RUN_ESA_ORBIT_VALIDATION.cmd` first runs
`python -m experiments.esa_orbit_validation.fetch_auxiliary_data`, which
downloads missing OMNI/NAIF files from the official sources and verifies every
SHA-256 against `auxiliary_sources.json`. Use `--check` to verify a staged copy
without network access. ESA COM/VAL archives remain a separate manual input
because the authenticated archive did not permit retrieval in this session.
