"""Scalar engineering checks; not a Basilisk execution or hardware validation."""
import math

R, H, F, C = 6378.137, 500.0, 8.2e9, 299792458.0
RATES = (4, 10, 16, 20, 50)
ETA = math.sqrt(0.95)

def link(elevation):
    e = math.radians(elevation)
    distance = math.sqrt((R + H)**2 - (R * math.cos(e))**2) - R * math.sin(e)
    angle = math.degrees(math.asin(R * math.cos(e) / (R + H)))
    fspl = 20 * math.log10(4 * math.pi * distance * 1000 * F / C)
    gain = 10 * math.log10(0.6 * (math.pi * 3 * F / C)**2)
    gt = gain - 10 * math.log10(200)
    cn0 = 3 - 1 + gt - fspl - 4 + 228.6
    margins = [cn0 - 10 * math.log10(rate * 1e6) - 6 for rate in RATES]
    return distance, angle, fspl, cn0, margins

def main():
    print('elevation, range_km, off_nadir_deg, FSPL_dB, CN0_dBHz, surplus_dB [4,10,16,20,50 Mbps]')
    for e in (10, 20, 25, 30, 45, 60, 90):
        d, a, l, n, s = link(e)
        print(e, *(round(x, 2) for x in (d, a, l, n, *s)), 'valid gain cone' if a <= 60 else 'EXTRAPOLATION')
    peak = 1361 * 0.06 * math.sqrt(2) * 0.9 * 0.224 * 0.85
    prep = 8 * 60 / 3600 / ETA
    theta, inertia, torque = math.radians(54), 0.14634, 0.0025
    tmin = 2 * math.sqrt(inertia * theta / torque)
    momentum = math.sqrt(inertia * torque * theta)
    print('peak solar W:', peak, 'prepoint Wh:', prep, '133/240 prepoints Wh:', 133*prep, 240*prep)
    print('ideal slew seconds:', tmin, 'peak Nms:', momentum)
    assert link(10)[1] > 60 and link(20)[1] > 60
    assert link(30)[1] < 60 and link(30)[4][2] > 0
    assert link(30)[4][-1] < 0
    assert 16_000_000 % 2_000_000 == 0
    assert 4_096_000_000 >= 240 * 16_000_000
    assert 4_096_000_000 * 8 > 2**31 - 1
    assert 19.7 < peak < 19.9 and int(6/prep) == 43
    assert momentum < 0.03
    print('Scalar assertions passed; no physical simulation performed.')

if __name__ == '__main__':
    main()
