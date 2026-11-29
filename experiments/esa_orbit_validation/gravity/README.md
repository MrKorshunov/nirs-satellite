# Gravity field source

`GGM03S-J2-only.txt` is copied verbatim from the official Basilisk 2.12.2
support-data file. It is included here so a clean install does not have to
fetch support data into a user profile. Upstream file:
[AVSLab/basilisk v2.12.2](https://github.com/AVSLab/basilisk/blob/v2.12.2/supportData/LocalGravData/GGM03S-J2-only.txt).
Its Git blob SHA-1 is `e8b773232d70ddd3e7696551d25438b4e2f5bf50`.

The upstream project uses the ISC License; its notice is included here:

> Copyright (c) 2016, Autonomous Vehicle Systems Lab, University of Colorado at Boulder
>
> Permission to use, copy, modify, and/or distribute this software for any
> purpose with or without fee is hereby granted, provided that the above
> copyright notice and this permission notice appear in all copies.
>
> THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES
> WITH REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF
> MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR
> ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
> WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN
> ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF
> OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.

The header specifies GM = `3.986004415e14 m^3/s^2`; the point-mass and J2
propagations both use this same GM. The J2-only field is zonal, so it needs the
Earth symmetry-axis direction but not Earth rotation about that axis. At each
selected SP3 epoch, the simulation sets the static J2000-to-ITRS DCM using the
same IERS-based frame transform as the initial state, then holds it fixed for
one orbit. The pole drift during a single forecast orbit is negligible at the
declared screening scale.

## Extended full-field screening

`GGM05G.ICGEM.gz` is the source gravity-coefficient file from the official
[University of Texas CSR GGM05 directory](https://download.csr.utexas.edu/pub/grace/GGM05/).
The extended runner converts its fully normalized coefficients to the format
expected by Basilisk. The source SHA-256 is
`6E25DED935FF08746820AD5C244623A6CBA6CE5C3545CC86C83D10C2D23DBF77`; converted
coefficient hashes, degree/order, GM, reference radius and tide system are stored
in `run_manifest.json` for each truncation (10, 20, 50 and 100).

The CSR notes specify GGM05G as a GRACE/GOCE satellite-only combination, fully
normalized, with zero-tide C20. They caution against use above approximately
degree 210 without smoothing. This run truncates at 100 and is not a current
high-resolution gravity reference. Unlike the old J2 run above, the extended
harmonic model updates the full Earth orientation matrix on every simulation
step using the frozen IERS EOP table.
