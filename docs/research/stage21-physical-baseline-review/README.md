# Stage 2.1 — engineering review of the CubeSat 6U baseline

Status: **draft / engineering proposals, not a validated replacement baseline**.
Starting point: PR #40, `3bd9ae4d9e62c2becb1550433d9a0dc7dc480ca0`.
Scope: civilian point imaging, one spacecraft; no planner changes, no phase 3 wheel electrical model, no full comparative series.

## 1. Configuration and traceability

Read-only review of `inputs/physical/cubesat6u.json`, `experiments/cubesat6u/{profile,geometry,electrical,run,verify}.py`, `experiments/stage02_integration/adapter.py`, `experiments/mission_03/{run,director_universal,universal_inputs,ballistics}.py`, `experiments/mission_01/{integration,parameters}.py`, `experiments/adcs_02/integration.py`. The current configuration and catalogue are unmodified. At the starting SHA, all four PR workflow runs were successful; this is not evidence that the candidate is validated.

| Quantity | Current baseline | Review disposition |
|---|---:|---|
| Body dimensions (Bx, By, Bz), m | 0.1, 0.2, 0.3 | retain |
| Mass, kg | 8.69 | retain; verify mass budget if hardware changes |
| Principal inertia, kg m² | 0.10535, 0.06777, 0.14634 | retain |
| Orbit | circular SSO, 500 km; descending mean local time 10:30 | retain; inclination and RAAN calculated by profile |
| Epoch | 2026-09-22 | retain |
| Nominal/control duration | 43200/21600 s | retain |
| Physical step | 1 s | retain |
| Camera integration | 1 s; synthetic point product 16000000 bytes | retain abstraction |
| Max off-nadir / min Sun elevation | 27° / 15° | retain |
| Attitude and rate thresholds | 1° / 0.007 rad/s | retain as simulation criteria, not optical quality certification |
| Storage quota | 192000000 bytes | candidate 4096000000 bytes |
| Effective payload data rate | 4000000 bit/s | candidate 16000000 bit/s |
| Packet | 500000 bytes | candidate 2000000 bytes |
| Ground elevation mask | 10° | candidate 30°, only after antenna and pointing gate |
| Battery | 100 Wh, initial 80 Wh, reserve 20 Wh | retain |
| Solar panels | three 0.06 m², normals +Bx,-Bx,-By | retain |
| Fill / cell / DC converter efficiency | 0.9 / 0.224 / 0.85 | retain |
| Battery round-trip efficiency | 0.95 | retain |
| Observation separation / prepoint / mixed reserve | 66 / 60 / 33 s | retain for historical reference; retest |
| Reaction wheel torque / momentum / speed | 2.5 mNm / 30 mNms / 5000 rpm | model assumptions; hardware version unresolved |
| Wheel electrical model | regime loads | retain; phase 3 excluded |

## 2. Mathematical description of the existing physics

Let N be inertial, E Earth-fixed, B body and R reference. DCM C_BN maps N components to B. The orbit state is r_N, v_N: dr/dt=v, dv/dt=a_g+a_sun+a_moon+a_drag+a_srp. Earth gravity uses GGM05G harmonics 50x50 and terrestrial-to-inertial rotation with IERS Earth orientation. The potential is proportional to GM/r times the spherical-harmonic sum (R_e/r)^l P_lm(sin latitude)[C_lm cos(m longitude)+S_lm sin(m longitude)], including the central term; acceleration is its gradient under the positive-potential convention. Third-body acceleration is GM_j[(r_j-r)/|r_j-r|³-r_j/|r_j|³]. Drag is -rho C_D A_drag |v_rel| v_rel/(2m); density NRLMSISE-00. SRP is proportional to shadow fraction, solar irradiance/c, reflectivity and projected area/m, directed away from Sun. The exact module settings and coefficients remain in profile/ballistics; no new force model is introduced. External disturbance *torques* and magnetic desaturation are not simulated separately.

Reference geometry: h=unit(r×v), y_R=unit(-r) in standby or unit(r_target-r) during pointing, x_R=unit(y_R×h), z_R=x_R×y_R. Nominal Bx along track, By nadir, Bz orbit normal; Earth-facing body face 1U×3U. Reference angular velocity is calculated from axis derivatives; implementation approximates Earth rotation as a fixed z-axis rate and omits the derivative of h in the reference derivative. This needs sensitivity testing, not an assertion of exact inertial reference tracking.

MRP kinematics: sigma_dot = [(1-sigma²)I+2[sigma×]+2 sigma sigma^T] omega/4. Principal inertia and ideal balanced wheels are simulated through Basilisk spacecraft and reactionWheelStateEffector; the total angular momentum obeys Hdot_N=L_external. For aligned axes, the idealized single-axis reduction is J omega_dot=-u, h_w_dot=u, h_w=J_s Omega. This reduction is not the full coupled Basilisk integrator equation. The attitude controller uses MRP tracking error, K=0.024, P=0.07, disabled integral action, Basilisk mrpFeedback and rwMotorTorque with aligned wheels and torque/speed limits. The feedback restoring terms are -K sigma_BR-P delta_omega, with additional dynamic/reference terms handled by the module. Do not equate motor torque to electric power.

Projected silhouette used by the geometry module is A(d)=0.06|d_x|+0.06|d_y|+0.02|d_z| in m² for unit direction d. This counts the two flush x faces once in projection and includes the extra 0.03 m² of the -By panel over the body face. Solar generation P_s=1361 (AU/r_sun)^2 f_shadow eta_cell eta_DC k_fill sum_i A_i max(0,n_i·s_B). With opposite x normals and one -y normal the maximum illuminated projected area is 0.06 sqrt(2)=0.08485 m², not 0.18 m²; P_s,max at 1 AU and no eclipse = 19.79 W. Actual Sun geometry and shadow vary. Battery: Q_next=clip(Q+dt/3600 * f(P_s-P_load),0,100), where f(p)=sqrt(0.95)p for p>=0 and p/sqrt(0.95) otherwise. This corresponds to the existing net-power message into SimpleBattery.

| Electrical state | W, baseline |
|---|---:|
| Standby | 6.863 |
| Preparation/orientation including idle camera | 14.863 |
| Imaging | 18.613 |
| Downlink + standby | 24.275 |
| Downlink + preparation | 32.275 |
| Safe | 6.623 |

Safe-mode guard 20.25 Wh, hysteresis 2.75 Wh, 5 s control cadence: no claim that safe mode prevents subsequent discharge in prolonged eclipse. Heater and propulsion off are simulation assumptions, not thermal or propulsion certification.

Optical access: off-nadir angle acos(unit(-r)·unit(r_target-r)) <=27°, target Sun elevation >=15°, plus existing geometric gate and physical state tolerances. Point product is generated on the one-second step on successful execution, not a simulated pushbroom image. FOV ~2.22° across track gives half-angle ~1.11°; a 1° pointing error leaves ~0.11° margin if centered. Rate error 0.007 rad/s = 0.401°/s, so continuous exposure within a real FOV cannot be inferred. Along-track response, smear, sampling, integration, and compression are not validated. 16 MB is a synthetic fixed product, not a derivation from 32 spectral bands.

Data balance in bytes: M_next=M+M_generated-M_transmitted, 0<=M<=M_cap; product admitted only if capacity suffices. TX requires access and available packet data. Model radio emits packets from the buffer, with one-second physical execution and a constant configured rate. Planner starts/ends may be rounded inward to physical ticks; ceil(start), floor(end) can remove <2 s total if both endpoints are fractional, so explicit residual and plan/fact reconciliation are required.

## 3. RF trade study — conditional, not a measured link

Primary sources (checked 2026-12-10):
- GomSpace NanoCom Link X: https://gomspace.com/product/nanocom-link-x/
- GomSpace DS 1046020 rev 10: https://gomspace.com/wp-content/uploads/2025/09/gs-ds-NanoCom-Link-1046020-10-2.pdf (RF, DC consumption, DVB-S2, AM8250 antenna and throughput, pp. 6, 28, 42, 54, 57).
- Anywaves wide beam antenna: https://anywaves.com/products/wide-beam-x-band-payload-telemetry-antenna/
- Simera Sense HyperScape100: https://simera-sense.com/products/hyperscape100/
- Basilisk docs: https://avslab.github.io/basilisk/

Link X: X-band 8–8.4 GHz, up to 33 dBm RF, 31 dBm with DSN filter. Its AM8250 antenna is narrow beam: using peak gain outside the documented beam would be invalid. Consider a separate broad antenna with >=-1 dBi realized gain within ±60° at 8.2 GHz. The cited antenna is an engineering example; its compatibility, polarization, integration, and feed losses must be confirmed. No claim is made about the actual installed O rev o ground station; a hypothetical 3 m dish, aperture efficiency 0.60, system temperature 200 K, matched circular polarization are assumptions. No actual spectrum allocation, ground receiving system or measured availability has been established.

Spherical preliminary geometry at R=6378.137 km, H=500 km:
d(e)=sqrt((R+H)^2-R² cos²(e))-R sin(e);
alpha(e)=asin[R cos(e)/(R+H)], off-nadir angle at spacecraft.
G_rx=10log10(eta(pi D f/c)^2)=46.01 dBi; G/T=23.00 dB/K.
L_fs=20log10(4pi d f/c).
C/N0=P_tx+G_tx+G/T-L_fs-L_other+228.6 in dBHz.
Assume P_tx=3 dBW, G_tx=-1 dBi (only within documented cone), L_other=4 dB aggregate feed/atmosphere/polarization/pointing allowance, required effective Eb/N0=3 dB and independent design margin=3 dB. Neither a guaranteed decoder threshold nor rain margin is established. Surplus S=C/N0-10log10(R_payload)-3-3.

| Elevation | Range km | Off-nadir deg | FSPL dB | C/N0 dBHz | S 4M | S 10M | S 16M | S 20M | S 50M |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
|10|1695.09|65.95|175.31|74.29|2.27|-1.71|-3.75|-4.72|-8.70|
|20|1192.99|60.62|172.26|77.34|5.32|1.34|-0.70|-1.67|-5.65|
|25|1031.94|57.18|171.00|78.60|6.58|2.60|0.56|-0.41|-4.39|
|30|909.50|53.42|169.90|79.70|7.68|3.70|1.66|0.69|-3.29|
|45|683.09|40.97|167.41|82.18|10.16|6.18|4.14|3.17|-0.81|
|60|570.52|27.62|165.85|83.75|11.73|7.75|5.71|4.74|0.76|
|90|500.00|0.00|164.70|84.89|12.87|8.89|6.85|5.88|1.90|

Rows 10° and 20° are arithmetic extrapolations ONLY, invalid for the selected antenna gain guarantee. At 30°, steady nadir attitude leaves 6.58° angular margin to the ±60° cone. Pointing toward a target up to 27° off nadir can violate this condition. The current director can start prepoint during a downlink; an explicit antenna boresight/access gate and a compatible command policy are necessary before adopting 30°/16 Mbps. This may also change feasible observation-to-TX transitions.

At QPSK 1/2, assuming 90% net framing efficiency and roll-off 0.2, 16 Mbps requires ~17.78 MBd / 21.33 MHz; 50 Mbps would require ~55.56 MBd, beyond the documented 50 MBd range for this assumed modulation. A different MODCOD could change this; not a blanket 50 Mbps hardware prohibition. 16 Mbps sends one 16 MB product in 8 s, 4 Mbps in 32 s; at 10/20/50 Mbps durations 12.8/6.4/2.56 s, respectively. Hypothetical 180 s fully usable contact: 90/225/360/450/1125 MB at 4/10/16/20/50 Mbps, before overhead not included in the useful-rate definition. Real contact durations must be measured from simulation.

Power: DS lists several power rails; typical SDR 5.9 W, interface 2.4 W and higher-power RF front end ~12.9–15 W at the specified supply conditions. This suggests ~21.2–23.3 W, not proof of a universal 17.412 W. Candidate 24 W is a rounded engineering allowance, not a verified worst-case bound. Need exact RF setting, supply voltages, off/idle/active policy, electrical interface and worst-case/thermal data. In candidate mode, TX plus preparation could reach 38.863 W. Check peak battery discharge, not just Wh.

## 4. Memory and information accounting

Camera vendor lists 128 GB EDAC-protected flash. It is not necessarily fully available as a shared spacecraft buffer. 4.096 GB is a proposed allocation, not an identified OBC flash module. All 240 products occupy 3.840 GB; 133 accessible old-window targets would occupy 2.128 GB. The 192 MB historical quota is artificial (12 products). Keep old value for regression and sweep 192/512/1024/2048/4096 MB only if scientifically useful.

Existing code assumes integer packet/product compatibility: 10,20,50 Mbps with one-second rate-sized packets do not divide 16 MB; 16 Mbps with 2 MB packets does. Storage candidate represents 32768000000 bits (>signed 32-bit); verify native Basilisk message types and buffer arithmetic, not just Python numeric representation. Universal program validation currently limits tasks to 64; test and revise independently before larger workloads. Do not silently drop tasks. Verify exact packet behavior of native transmitter, final partial product/packet, empty/full buffer, fractional contact edges and timing. Candidate overrides are inactive and no planner implementation has been changed.

## 5. Energy and attitude issues

Existing `run.budget` estimates minimum idle battery over the horizon with 0.75 generation derating, subtracts 20.25 Wh and 6 Wh preparation contingency; it charges observation 11.75/(3600 sqrt(.95)) Wh per second and downlink 17.412/(3600 sqrt(.95)) Wh per second. Solar credit is accounted once. The existing extra preparation load is 8 W. One isolated 60 s preparation costs 0.13680 Wh battery-equivalent ignoring changed generation, so 6 Wh covers only 43 complete preparation intervals. An upper bound for 133 intervals is 18.194 Wh, for 240 is 32.831 Wh; these are NOT measured consumption or attainable schedules. Count actual prepoint intervals, their union, mode overlap, and lost solar generation versus reference. Retain historic energy baseline; do not conclude the constraint is nonbinding under changed memory/rate/mask.

Camera current vendor page supports 7.75 W imaging and 4 W idle; the older 7/2.7 W values are not silently mixed in. Reconcile all equipment versions before mass/power budget sign-off.

Wheel limits are assumptions for the selected configuration. The iADCS400 product-family literature includes different wheel options; 30 mNms/2.5 mNm cannot be assigned to every version. A separate 2 mNm / 1.5,3,6 mNms family specification must be reconciled with the actual selected wheel. The configured rotor inertia is inferred from 0.03/(5000*2pi/60) = 5.72958e-5 kg m². For an ideal rest-to-rest, single-axis 54° slew about Jmax, bang-bang t_min=2 sqrt(J theta/u)=14.86 s, peak momentum sqrt(J u theta)=0.01857 Nms, not a bound on actual closed-loop settling time. The historical isolated slews and misses at reduced reserve cannot establish that all real-catalog transitions are feasible. Check all representative observation→observation and mixed observation→TX / TX→observation transitions; include the antenna pointing condition, settling and rate thresholds. Retain 66/60/33 s until these tests and curator approval.

## 6. Acceptance and next checks

This change set contains engineering documentation, an inactive proposal and an independently reproducible scalar calculator. It deliberately does not activate a new configuration or claim new Basilisk results. Local execution environment lacked Basilisk/astropy and could not clone the repository because of network/DNS restrictions. Native integer types, attitude/antenna integration, new physical execution and updated CI results are open.

After review, use an isolated experimental configuration and preserve the original baseline. Required: verify 1 s packet and data ledger at 16 Mbps with 4.096 GB; >64 ordered tasks without truncation; enforce cone and mask at each TX tick and check prepoint conflicts; update contact window generation consistently with execution; recompute accepted catalogue opportunities at 6 h / 12 h (old 51/133 only historical); test charge histories and preparation bounds; test representative consecutive slews including mixed transitions; verify plan/fact packet volume, completed observations, delivered data, memory peak, minimum charge, maximum attitude error/rate/wheel speed/momentum, and exclusion reasons. Run targeted regression and four workflows, record actual commands, SHA, logs and outputs. No comparative series or phase 3.

Do not approve or merge this draft as a final physics baseline until the above checks pass and hardware assumptions are explicitly agreed.
